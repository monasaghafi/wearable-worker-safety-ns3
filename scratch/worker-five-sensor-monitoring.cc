/* Periodic sensor uplinks -> received-window readiness -> modeled inference -> monitor.
 * Inference is a configurable service-time model, not a Bi-LSTM implementation. */
#include "worker-edge-queue.h"
#include "worker-sensor-packet.h"

#include "ns3/core-module.h"
#include "ns3/lorawan-module.h"
#include "ns3/mobility-module.h"
#include "ns3/network-module.h"
#include "ns3/point-to-point-module.h"

#include <algorithm>
#include <cmath>
#include <deque>
#include <iomanip>
#include <iostream>
#include <map>
#include <vector>

using namespace ns3;
using namespace ns3::lorawan;

namespace
{
struct SensorSample
{
    uint32_t worker;
    Time generated;
    Time submitted;
    Time firstTx = Seconds(-1);
    Time gatewayRx = Seconds(-1);
    Time edgeStart = Seconds(-1);
    Time edgeEnd = Seconds(-1);
    Time monitorRx = Seconds(-1);
    uint32_t sequence{0};
    bool windowReady{false};
    WorkerSensorPacket wire;
};

std::map<uint64_t, SensorSample> samples;
uint32_t transmissions = 0;
WorkerEdgeQueue edgeQueue;
Time processingTime;
uint32_t reportBytes = 16;
Ptr<NetDevice> resultLink;
std::map<uint64_t, uint64_t> reportSources;
uint32_t windowSize = 50;
bool timeWindow = false;
uint32_t maxMissing = 0;
double maxSampleAge = 2.0;
int invalidSensor = -1;
std::vector<std::deque<uint64_t>> histories;

/** Log a packet event with its stable UID and worker identity. */
void
LogEvent(const std::string& event, Ptr<const Packet> packet)
{
    auto it = samples.find(packet->GetUid());
    if (it == samples.end())
    {
        return;
    }
    std::cout << event << ",time=" << Simulator::Now().GetSeconds() << ",uid=" << packet->GetUid()
              << ",worker=" << it->second.worker << ",sequence=" << it->second.sequence
              << ",size=" << packet->GetSize() << '\n';
}

/** Submit one previously generated packet after application spreading. */
void
SubmitSample(Ptr<EndDeviceLorawanMac> mac, Ptr<Packet> packet)
{
    LogEvent("SUBMIT", packet);
    mac->Send(packet);
}

/** Print decoded physical readings; invalid values are explicitly NA. */
void
LogSensor(const std::string& event, uint64_t uid, const WorkerSensorPacket& data)
{
    const auto values = data.Values();
    const std::array<std::string, 5> names{"temperatureC",
                                           "humidityPct",
                                           "coPpm",
                                           "spo2Pct",
                                           "heartBpm"};
    std::cout << event << ",time=" << Simulator::Now().GetSeconds() << ",uid=" << uid
              << ",worker=" << data.worker << ",sequence=" << data.sequence
              << ",generatedMs=" << data.generatedMs
              << ",validity=" << static_cast<unsigned>(data.validity)
              << ",applicationBytes=" << WorkerSensorPacket::SIZE;
    for (std::size_t i = 0; i < names.size(); ++i)
    {
        std::cout << ',' << names[i] << '=';
        if (values[i])
        {
            std::cout << *values[i];
        }
        else
        {
            std::cout << "NA";
        }
    }
    std::cout << '\n';
}

/** Generate at the common event time; apply the supplied independent offset. */
void
GenerateSample(Ptr<EndDeviceLorawanMac> mac,
               uint32_t bytes,
               uint32_t worker,
               uint32_t sequence,
               Time offset)
{
    NS_ABORT_MSG_IF(bytes != WorkerSensorPacket::SIZE, "Five-sensor payload size must be 22 bytes");
    const int64_t ms = Simulator::Now().GetMilliSeconds();
    NS_ABORT_MSG_IF(ms < 0 || static_cast<uint64_t>(ms) > UINT32_MAX, "Session timestamp overflow");
    // Illustrative deterministic readings; not a physiological or hazard model.
    WorkerSensorPacket::Readings readings{25.34 + 0.01 * (sequence % 10) + 0.01 * worker,
                                          45.67 + 0.01 * (sequence % 10),
                                          25.3 + 0.1 * (sequence % 10),
                                          97.5,
                                          72.3 + 0.1 * (sequence % 5)};
    if (invalidSensor >= 0)
    {
        readings.at(invalidSensor).reset();
    }
    const auto wire = WorkerSensorPacket::FromValues(static_cast<uint16_t>(worker),
                                                     sequence,
                                                     static_cast<uint32_t>(ms),
                                                     readings);
    const auto encoded = wire.Encode();
    auto packet = Create<Packet>(encoded.data(), encoded.size());
    samples.emplace(packet->GetUid(),
                    SensorSample{worker, Simulator::Now(), Simulator::Now() + offset});
    samples.at(packet->GetUid()).sequence = sequence;
    samples.at(packet->GetUid()).wire = wire;
    LogEvent("GENERATED", packet);
    LogSensor("SENSOR_ENCODED", packet->GetUid(), wire);
    Simulator::Schedule(offset, &SubmitSample, mac, packet);
}

/** Log each first packet transmission in this no-repetition scenario. */
void
OnTransmission(Ptr<const Packet> packet)
{
    auto it = samples.find(packet->GetUid());
    if (it != samples.end())
    {
        ++transmissions;
        if (it->second.firstTx.IsNegative())
        {
            it->second.firstTx = Simulator::Now();
        }
        LogEvent("MAC_TX", packet);
    }
}

/** Log an edge event against the originating sensor packet identity. */
void
LogEdge(const std::string& event, uint64_t sourceUid)
{
    const auto& sample = samples.at(sourceUid);
    std::cout << event << ",time=" << Simulator::Now().GetSeconds() << ",uid=" << sourceUid
              << ",worker=" << sample.worker << ",sequence=" << sample.sequence
              << ",windowReady=" << sample.windowReady << '\n';
}

/** Mark completion and transmit a synthetic result frame; no risk label is inferred. */
void
CompleteProcessing(uint64_t sourceUid)
{
    samples.at(sourceUid).edgeEnd = Simulator::Now();
    LogEdge("EDGE_DONE", sourceUid);
    auto report = Create<Packet>(reportBytes);
    reportSources.emplace(report->GetUid(), sourceUid);
    LogEdge("RESULT_SUBMIT", sourceUid);
    const bool accepted = resultLink->Send(report, resultLink->GetBroadcast(), 0x800);
    NS_ABORT_MSG_IF(!accepted, "Backhaul result frame rejected");
}

/** Mark the start of non-preemptive per-packet edge processing. */
void
StartProcessing(uint64_t sourceUid)
{
    samples.at(sourceUid).edgeStart = Simulator::Now();
    LogEdge("EDGE_START", sourceUid);
    const Time service = samples.at(sourceUid).windowReady ? processingTime : Seconds(0);
    Simulator::Schedule(service, &CompleteProcessing, sourceUid);
}

/** Deliver an unconfirmed sensor uplink to the local edge application's FIFO. */
bool
ReceiveAtEdge(Ptr<NetDevice> device,
              Ptr<const Packet> packet,
              uint16_t protocol,
              const Address& sender)
{
    const uint64_t uid = packet->GetUid();
    auto it = samples.find(uid);
    if (it != samples.end() && it->second.gatewayRx.IsNegative())
    {
        // Decode the actual application bytes, not simulator tags or source values.
        auto application = packet->Copy();
        LorawanMacHeader macHeader;
        LoraFrameHeader frame;
        frame.SetAsUplink();
        application->RemoveHeader(macHeader);
        application->RemoveHeader(frame);
        NS_ABORT_MSG_IF(!macHeader.IsUplink() || frame.GetFPort() != 1 ||
                            application->GetSize() != WorkerSensorPacket::SIZE,
                        "Unexpected uplink sensor framing");
        WorkerSensorPacket::Bytes bytes{};
        application->CopyData(bytes.data(), bytes.size());
        const auto decoded = WorkerSensorPacket::Decode(bytes.data(), bytes.size());
        NS_ABORT_MSG_IF(bytes != it->second.wire.Encode(), "Sensor payload changed in transit");
        it->second.gatewayRx = Simulator::Now();
        LogEvent("GATEWAY_RX", packet);
        LogSensor("SENSOR_DECODED", uid, decoded);
        auto& history = histories.at(decoded.worker);
        if (decoded.validity == 0x1f)
        {
            history.push_back(uid);
            if (timeWindow)
            {
                std::sort(history.begin(), history.end(), [](uint64_t left, uint64_t right) {
                    return samples.at(left).sequence < samples.at(right).sequence;
                });
                const auto newest = samples.at(history.back()).sequence;
                while (newest - samples.at(history.front()).sequence >= windowSize)
                {
                    history.pop_front();
                }
            }
            else if (history.size() > windowSize)
            {
                history.pop_front();
            }
        }
        uint32_t minSequence = history.empty() ? 0 : samples.at(history.front()).sequence;
        uint32_t maxSequence = minSequence;
        Time firstGeneration = history.empty() ? Seconds(0) : samples.at(history.front()).generated;
        Time lastGeneration = firstGeneration;
        for (auto historyUid : history)
        {
            const auto& previous = samples.at(historyUid);
            minSequence = std::min(minSequence, previous.sequence);
            maxSequence = std::max(maxSequence, previous.sequence);
            firstGeneration = Min(firstGeneration, previous.generated);
            lastGeneration = Max(lastGeneration, previous.generated);
        }
        const uint32_t sequenceSpan = history.empty() ? 0 : maxSequence - minSequence + 1;
        it->second.windowReady = decoded.validity == 0x1f && history.size() == windowSize;
        if (timeWindow)
        {
            const auto start = NanoSeconds(
                edgeQueue.ProjectedStart(Simulator::Now().GetNanoSeconds()));
            it->second.windowReady =
                decoded.validity == 0x1f && maxSequence + 1 >= windowSize &&
                maxSequence - it->second.sequence < windowSize &&
                history.size() >= windowSize - maxMissing &&
                (start - lastGeneration).GetSeconds() <= maxSampleAge;
        }
        std::cout << "WINDOW_STATE,time=" << Simulator::Now().GetSeconds() << ",uid=" << uid
                  << ",worker=" << it->second.worker << ",sequence=" << it->second.sequence
                  << ",count=" << history.size() << ",ready=" << it->second.windowReady
                  << ",firstGenerated=" << firstGeneration.GetSeconds()
                  << ",lastGenerated=" << lastGeneration.GetSeconds()
                  << ",sequenceSpan=" << sequenceSpan
                  << ",missingWithinSpan=" << sequenceSpan - history.size() << '\n';
        if (it->second.windowReady)
        {
            const auto slot = edgeQueue.Reserve(Simulator::Now().GetNanoSeconds());
            Simulator::Schedule(NanoSeconds(slot.first) - Simulator::Now(), &StartProcessing, uid);
        }
        else
        {
            // Raw readings may reach the monitor before inference has enough history.
            Simulator::ScheduleNow(&StartProcessing, uid);
        }
    }
    return true;
}

/** Receive a result at the monitor endpoint; UI rendering delay is not modeled. */
bool
ReceiveAtMonitor(Ptr<NetDevice> device,
                 Ptr<const Packet> packet,
                 uint16_t protocol,
                 const Address& sender)
{
    auto it = reportSources.find(packet->GetUid());
    if (it != reportSources.end())
    {
        const auto uid = it->second;
        if (samples.at(uid).monitorRx.IsNegative())
        {
            samples.at(uid).monitorRx = Simulator::Now();
            LogEdge("MONITOR_RX", uid);
        }
    }
    return true;
}

/** Log a PHY failure observation; counts are events, not inferred packet losses. */
void
OnFailure(std::string reason, Ptr<const Packet> packet, uint32_t systemId)
{
    auto it = samples.find(packet->GetUid());
    if (it != samples.end())
    {
        std::cout << "PHY_FAILURE,time=" << Simulator::Now().GetSeconds()
                  << ",uid=" << packet->GetUid() << ",worker=" << it->second.worker
                  << ",reason=" << reason << ",systemId=" << systemId << '\n';
    }
}
} // namespace

/** Build an equal-distance ring and generate one alert per idle device. */
int
main(int argc, char* argv[])
{
    uint32_t payloadBytes = WorkerSensorPacket::SIZE;
    uint32_t sf = 7;
    double distanceMeters = 10;
    uint32_t nDevices = 1;
    double spread = 0;
    double deadline = 5;
    double processingMs = 0;
    uint32_t samplesPerDevice = 60;
    double periodSeconds = 2;
    CommandLine cmd(__FILE__);
    cmd.AddValue("devices", "Number of sensor devices (1-200)", nDevices);
    cmd.AddValue("spread", "Uniform application offset from 0 to this many seconds", spread);
    cmd.AddValue("deadline",
                 "Evaluation deadline from sample generation to monitor receipt",
                 deadline);
    cmd.AddValue("payloadBytes", "Application bytes, excluding modeled headers", payloadBytes);
    cmd.AddValue("sf", "Spreading factor from 7 to 12 at 125 kHz", sf);
    cmd.AddValue("distance", "Device-gateway distance in meters (1 to 100)", distanceMeters);
    cmd.AddValue("edgeProcessingMs",
                 "Hypothetical per-packet processing time; calibrate on NanoPi",
                 processingMs);
    cmd.AddValue("reportBytes",
                 "Synthetic result-frame payload; no IP headers modeled",
                 reportBytes);
    cmd.AddValue("samplesPerDevice", "Readings generated per device", samplesPerDevice);
    cmd.AddValue("period", "Nominal sample generation interval, seconds", periodSeconds);
    cmd.AddValue("windowSize",
                 "Last received readings needed for an inference timing job",
                 windowSize);
    cmd.AddValue("invalidSensor", "Test-only invalid sensor index (-1 none; 0-4)", invalidSensor);
    cmd.AddValue("timeWindow", "Align the window to nominal sample sequence slots", timeWindow);
    cmd.AddValue("maxMissing", "Maximum empty slots in an aligned window", maxMissing);
    cmd.AddValue("maxSampleAge", "Maximum newest-sample age at edge service start (s)", maxSampleAge);
    cmd.Parse(argc, argv);
    NS_ABORT_MSG_IF(maxMissing >= windowSize || !std::isfinite(maxSampleAge) || maxSampleAge <= 0 ||
                        (!timeWindow && maxMissing != 0),
                    "Require maxMissing < windowSize, positive age, and aligned mode for gaps");
    NS_ABORT_MSG_IF(payloadBytes != WorkerSensorPacket::SIZE || invalidSensor < -1 ||
                        invalidSensor > 4,
                    "Require exactly 22 sensor bytes and invalidSensor -1 through 4");
    NS_ABORT_MSG_IF(samplesPerDevice < 2 || samplesPerDevice > 1000 ||
                        nDevices * samplesPerDevice > 20000 || windowSize < 1 ||
                        windowSize > 1000 || !std::isfinite(periodSeconds) || periodSeconds < 0.1 ||
                        periodSeconds > 3600 || spread > periodSeconds,
                    "Require 2-1000 samples/device, <=20000 total, window 1-1000, period 0.1-3600 "
                    "s, spread<=period");
    NS_ABORT_MSG_IF(!std::isfinite(processingMs) || processingMs < 0 || processingMs > 1000 ||
                        reportBytes < 1 || reportBytes > 1400,
                    "Require edgeProcessingMs 0-1000 and reportBytes 1-1400");
    processingTime = Seconds(processingMs / 1000);
    edgeQueue = WorkerEdgeQueue(processingTime.GetNanoSeconds());
    NS_ABORT_MSG_IF(sf < 7 || sf > 12 || payloadBytes < 1 || payloadBytes > 50,
                    "Require SF7-SF12 and application payload 1-50 bytes");
    NS_ABORT_MSG_IF(!std::isfinite(distanceMeters) || distanceMeters < 1 || distanceMeters > 100,
                    "Require finite distance between 1 and 100 meters");

    NS_ABORT_MSG_IF(nDevices < 1 || nDevices > 200 || !std::isfinite(spread) || spread < 0 ||
                        spread > 30 || !std::isfinite(deadline) || deadline <= 0 || deadline > 60,
                    "Require 1-200 devices, spread 0-30 s and deadline (0,60] s");
    NodeContainer devices;
    devices.Create(nDevices);
    histories.resize(nDevices);
    NodeContainer gateways;
    gateways.Create(1);
    MobilityHelper mobility;
    mobility.SetMobilityModel("ns3::ConstantPositionMobilityModel");
    mobility.Install(devices);
    mobility.Install(gateways);
    for (uint32_t i = 0; i < nDevices; ++i)
    {
        const double angle = 2 * std::acos(-1.0) * i / nDevices;
        const Vector position(distanceMeters * std::cos(angle),
                              distanceMeters * std::sin(angle),
                              0);
        devices.Get(i)->GetObject<MobilityModel>()->SetPosition(position);
    }
    gateways.Get(0)->GetObject<MobilityModel>()->SetPosition(Vector(0, 0, 0));
    auto loss = CreateObject<LogDistancePropagationLossModel>();
    loss->SetPathLossExponent(3.76);
    loss->SetReference(1, 7.7);
    auto channel =
        CreateObject<LoraChannel>(loss, CreateObject<ConstantSpeedPropagationDelayModel>());
    LoraPhyHelper phy;
    phy.SetChannel(channel);
    LorawanMacHelper mac;
    mac.SetAddressGenerator(CreateObject<LoraDeviceAddressGenerator>(54, 1864));
    LoraHelper helper;
    phy.SetDeviceType(LoraPhyHelper::ED);
    mac.SetDeviceType(LorawanMacHelper::ED_A);
    helper.Install(phy, mac, devices);
    phy.SetDeviceType(LoraPhyHelper::GW);
    mac.SetDeviceType(LorawanMacHelper::GW);
    helper.Install(phy, mac, gateways);
    auto offsets = CreateObject<UniformRandomVariable>();
    offsets->SetStream(77);
    for (uint32_t i = 0; i < nDevices; ++i)
    {
        auto device = DynamicCast<LoraNetDevice>(devices.Get(i)->GetDevice(0));
        auto deviceMac = DynamicCast<EndDeviceLorawanMac>(device->GetMac());
        deviceMac->SetDataRate(static_cast<uint8_t>(12 - sf));
        deviceMac->SetAttribute("ADR", BooleanValue(false));
        NS_ABORT_MSG_IF(
            !deviceMac->TraceConnectWithoutContext("SentNewPacket", MakeCallback(&OnTransmission)),
            "Cannot connect TX trace");
        const double offset = offsets->GetValue(0, 1) * spread;
        for (uint32_t sequence = 0; sequence < samplesPerDevice; ++sequence)
        {
            Simulator::Schedule(Seconds(1 + sequence * periodSeconds),
                                &GenerateSample,
                                deviceMac,
                                payloadBytes,
                                i,
                                sequence,
                                Seconds(offset));
        }
    }
    auto gateway = DynamicCast<LoraNetDevice>(gateways.Get(0)->GetDevice(0));
    gateway->SetReceiveCallback(MakeCallback(&ReceiveAtEdge));

    for (const auto& reason : {std::string("INTERFERENCE"),
                               std::string("NO_MORE_RECEIVERS"),
                               std::string("UNDER_SENSITIVITY"),
                               std::string("GATEWAY_TRANSMITTING")})
    {
        const std::map<std::string, std::string> traceNames = {
            {"INTERFERENCE", "LostPacketBecauseInterference"},
            {"NO_MORE_RECEIVERS", "LostPacketBecauseNoMoreReceivers"},
            {"UNDER_SENSITIVITY", "LostPacketBecauseUnderSensitivity"},
            {"GATEWAY_TRANSMITTING", "NoReceptionBecauseTransmitting"}};
        NS_ABORT_MSG_IF(
            !gateway->GetPhy()->TraceConnectWithoutContext(traceNames.at(reason),
                                                           MakeBoundCallback(&OnFailure, reason)),
            "Cannot connect gateway PHY trace");
    }

    auto monitorNode = CreateObject<Node>();
    PointToPointHelper p2p;
    p2p.SetDeviceAttribute("DataRate", StringValue("5Mbps"));
    p2p.SetChannelAttribute("Delay", StringValue("2ms"));
    auto link = p2p.Install(monitorNode, gateways.Get(0));
    resultLink = link.Get(1);
    link.Get(0)->SetReceiveCallback(MakeCallback(&ReceiveAtMonitor));

    auto firstDevice = DynamicCast<LoraNetDevice>(devices.Get(0)->GetDevice(0));
    auto firstMac = DynamicCast<EndDeviceLorawanMac>(firstDevice->GetMac());
    Time airtime;
    Time recovery;
    NS_ABORT_MSG_IF(
        !firstMac->EstimateDutyCycleImpact(Create<Packet>(payloadBytes), airtime, recovery),
        "Cannot estimate packet airtime");
    const double observationEnd = 1 + (samplesPerDevice - 1) * periodSeconds + spread +
                                  nDevices * samplesPerDevice * processingTime.GetSeconds() + 10;
    std::cout << std::fixed << std::setprecision(9) << "FIVE_SENSOR_CONFIG,devices=" << nDevices
              << ",gateways=1,payloadBytes=" << payloadBytes << ",sf=" << sf
              << ",bandwidth=125000,distance=" << distanceMeters << ",spread=" << spread
              << ",deadline=" << deadline << ",predictedAirtime=" << airtime.GetSeconds()
              << ",seed=" << RngSeedManager::GetSeed() << ",run=" << RngSeedManager::GetRun()
              << ",observationEnd=" << observationEnd << ",edgeProcessingMs=" << processingMs
              << ",reportBytes=" << reportBytes << ",samplesPerDevice=" << samplesPerDevice
              << ",period=" << periodSeconds << ",windowSize=" << windowSize
              << ",timeWindow=" << timeWindow << ",maxMissing=" << maxMissing
              << ",maxSampleAge=" << maxSampleAge
              << ",invalidSensor=" << invalidSensor
              << ",measurementEnd=" << 1 + (samplesPerDevice - 1) * periodSeconds
              << ",modeledBandRecovery=" << recovery.GetSeconds()
              << ",backhaulDelay=0.002,backgroundPackets=0,geometry=equal_distance_ring"
              << ",inferenceModel=constant_service_time,edgeQueue=single_FIFO"
              << ",transport=raw_point_to_point_no_IP,actualBiLSTM=0"
              << ",aggregation="
              << (timeWindow ? "sequence_slots_no_imputation" : "last_received_window_no_imputation")
              << ",networkServerControlPlane=not_"
                 "modeled,ADR=0,payloadEncoding=worker_sensor_v1,gasType=CO,coScale=10\n";
    std::cout << "SENSOR_CONFIG,invalidSensor=" << invalidSensor
              << ",source=illustrative_synthetic,features=5\n";
    for (uint32_t i = 0; i < nDevices; ++i)
    {
        const Vector p = devices.Get(i)->GetObject<MobilityModel>()->GetPosition();
        std::cout << "NODE,worker=" << i << ",x=" << p.x << ",y=" << p.y << ",z=" << p.z << '\n';
    }
    Simulator::Stop(Seconds(observationEnd));
    Simulator::Run();
    uint32_t received = 0;
    uint32_t onTime = 0;
    uint32_t gatewayReceived = 0;
    for (const auto& [uid, sample] : samples)
    {
        gatewayReceived += !sample.gatewayRx.IsNegative();
        if (!sample.monitorRx.IsNegative())
        {
            ++received;
            onTime += (sample.monitorRx - sample.generated).GetSeconds() <= deadline;
        }
    }
    std::cout << "FIVE_SENSOR_RESULT,generated=" << samples.size()
              << ",transmissions=" << transmissions << ",gatewayReceived=" << gatewayReceived
              << ",monitorReceived=" << received << ",onTime=" << onTime
              << ",monitorDelivery=" << 100.0 * received / (nDevices * samplesPerDevice)
              << ",deadlineDelivery=" << 100.0 * onTime / (nDevices * samplesPerDevice) << '\n';
    Simulator::Destroy();
    // Packet loss is a valid experiment outcome, not an execution failure.
    return samples.size() == nDevices * samplesPerDevice ? 0 : 1;
}
