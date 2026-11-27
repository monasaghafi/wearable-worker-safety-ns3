/* Controlled multi-device uplink; no background traffic or edge/return path. */
#include "ns3/core-module.h"
#include "ns3/lorawan-module.h"
#include "ns3/mobility-module.h"
#include "ns3/network-module.h"
#include "ns3/point-to-point-module.h"

#include <cmath>
#include <iomanip>
#include <iostream>
#include <map>

using namespace ns3;
using namespace ns3::lorawan;

namespace
{
struct Alert
{
    uint32_t worker;
    Time generated;
    Time submitted;
    Time firstTx = Seconds(-1);
    Time serverRx = Seconds(-1);
};

std::map<uint64_t, Alert> alerts;
uint32_t transmissions = 0;

/** Log a packet event with its stable UID and worker identity. */
void
LogEvent(const std::string& event, Ptr<const Packet> packet)
{
    auto it = alerts.find(packet->GetUid());
    if (it == alerts.end())
    {
        return;
    }
    std::cout << event << ",time=" << Simulator::Now().GetSeconds() << ",uid=" << packet->GetUid()
              << ",worker=" << it->second.worker << ",size=" << packet->GetSize() << '\n';
}

/** Submit one previously generated packet after application spreading. */
void
SubmitAlert(Ptr<EndDeviceLorawanMac> mac, Ptr<Packet> packet)
{
    LogEvent("SUBMIT", packet);
    mac->Send(packet);
}

/** Generate at the common event time; apply the supplied independent offset. */
void
GenerateAlert(Ptr<EndDeviceLorawanMac> mac, uint32_t bytes, uint32_t worker, Time offset)
{
    auto packet = Create<Packet>(bytes);
    alerts.emplace(packet->GetUid(), Alert{worker, Simulator::Now(), Simulator::Now() + offset});
    LogEvent("GENERATED", packet);
    Simulator::Schedule(offset, &SubmitAlert, mac, packet);
}

/** Log each first packet transmission in this no-repetition scenario. */
void
OnTransmission(Ptr<const Packet> packet)
{
    auto it = alerts.find(packet->GetUid());
    if (it != alerts.end())
    {
        ++transmissions;
        if (it->second.firstTx.IsNegative())
        {
            it->second.firstTx = Simulator::Now();
        }
        LogEvent("MAC_TX", packet);
    }
}

/** Log successful gateway reception. */
void
OnGateway(Ptr<const Packet> packet)
{
    LogEvent("GATEWAY_RX", packet);
}

/** Record first server receipt for the offered alert. */
void
OnServer(Ptr<const Packet> packet)
{
    auto it = alerts.find(packet->GetUid());
    if (it != alerts.end() && it->second.serverRx.IsNegative())
    {
        it->second.serverRx = Simulator::Now();
        LogEvent("SERVER_RX", packet);
    }
}

/** Log a PHY failure observation; counts are events, not inferred packet losses. */
void
OnFailure(std::string reason, Ptr<const Packet> packet, uint32_t systemId)
{
    auto it = alerts.find(packet->GetUid());
    if (it != alerts.end())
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
    uint32_t payloadBytes = 10;
    uint32_t sf = 7;
    double distanceMeters = 10;
    uint32_t nDevices = 1;
    double spread = 0;
    double deadline = 5;
    CommandLine cmd(__FILE__);
    cmd.AddValue("devices", "Number of devices, one alert each (1-200)", nDevices);
    cmd.AddValue("spread", "Uniform application offset from 0 to this many seconds", spread);
    cmd.AddValue("deadline", "Evaluation deadline since generation, in seconds", deadline);
    cmd.AddValue("payloadBytes", "Application bytes, excluding modeled headers", payloadBytes);
    cmd.AddValue("sf", "Spreading factor from 7 to 12 at 125 kHz", sf);
    cmd.AddValue("distance", "Device-gateway distance in meters (1 to 100)", distanceMeters);
    cmd.Parse(argc, argv);
    NS_ABORT_MSG_IF(sf < 7 || sf > 12 || payloadBytes < 1 || payloadBytes > 50,
                    "Require SF7-SF12 and application payload 1-50 bytes");
    NS_ABORT_MSG_IF(!std::isfinite(distanceMeters) || distanceMeters < 1 || distanceMeters > 100,
                    "Require finite distance between 1 and 100 meters");

    NS_ABORT_MSG_IF(nDevices < 1 || nDevices > 200 || !std::isfinite(spread) || spread < 0 ||
                        spread > 30 || !std::isfinite(deadline) || deadline <= 0 || deadline > 60,
                    "Require 1-200 devices, spread 0-30 s and deadline (0,60] s");
    NodeContainer devices;
    devices.Create(nDevices);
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
        NS_ABORT_MSG_IF(
            !deviceMac->TraceConnectWithoutContext("SentNewPacket", MakeCallback(&OnTransmission)),
            "Cannot connect TX trace");
        const double offset = offsets->GetValue(0, 1) * spread;
        Simulator::Schedule(Seconds(1),
                            &GenerateAlert,
                            deviceMac,
                            payloadBytes,
                            i,
                            Seconds(offset));
    }
    auto gateway = DynamicCast<LoraNetDevice>(gateways.Get(0)->GetDevice(0));
    NS_ABORT_MSG_IF(
        !gateway->GetMac()->TraceConnectWithoutContext("ReceivedPacket", MakeCallback(&OnGateway)),
        "Cannot connect gateway RX trace");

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

    auto serverNode = CreateObject<Node>();
    PointToPointHelper p2p;
    p2p.SetDeviceAttribute("DataRate", StringValue("5Mbps"));
    p2p.SetChannelAttribute("Delay", StringValue("2ms"));
    auto link = p2p.Install(serverNode, gateways.Get(0));
    P2PGwRegistration_t registration;
    registration.emplace_back(DynamicCast<PointToPointNetDevice>(link.Get(0)), gateways.Get(0));
    NetworkServerHelper serverHelper;
    serverHelper.SetGatewaysP2P(registration);
    serverHelper.SetEndDevices(devices);
    serverHelper.EnableAdr(false);
    auto apps = serverHelper.Install(serverNode);
    auto server = DynamicCast<NetworkServer>(apps.Get(0));
    NS_ABORT_MSG_IF(!server->TraceConnectWithoutContext("ReceivedPacket", MakeCallback(&OnServer)),
                    "Cannot connect server RX trace");
    ForwarderHelper forwarder;
    forwarder.Install(gateways);

    auto firstDevice = DynamicCast<LoraNetDevice>(devices.Get(0)->GetDevice(0));
    auto firstMac = DynamicCast<EndDeviceLorawanMac>(firstDevice->GetMac());
    Time airtime;
    Time recovery;
    NS_ABORT_MSG_IF(
        !firstMac->EstimateDutyCycleImpact(Create<Packet>(payloadBytes), airtime, recovery),
        "Cannot estimate packet airtime");
    const double observationEnd = 1 + std::max(spread, deadline) + 5;
    std::cout << std::fixed << std::setprecision(9) << "CONTROLLED_CONFIG,devices=" << nDevices
              << ",gateways=1,payloadBytes=" << payloadBytes << ",sf=" << sf
              << ",bandwidth=125000,distance=" << distanceMeters << ",spread=" << spread
              << ",deadline=" << deadline << ",predictedAirtime=" << airtime.GetSeconds()
              << ",seed=" << RngSeedManager::GetSeed() << ",run=" << RngSeedManager::GetRun()
              << ",observationEnd=" << observationEnd
              << ",backhaulDelay=0.002,backgroundPackets=0,geometry=equal_distance_ring\n";
    for (uint32_t i = 0; i < nDevices; ++i)
    {
        const Vector p = devices.Get(i)->GetObject<MobilityModel>()->GetPosition();
        std::cout << "NODE,worker=" << i << ",x=" << p.x << ",y=" << p.y << ",z=" << p.z << '\n';
    }
    Simulator::Stop(Seconds(observationEnd));
    Simulator::Run();
    uint32_t received = 0;
    uint32_t onTime = 0;
    for (const auto& [uid, alert] : alerts)
    {
        if (!alert.serverRx.IsNegative())
        {
            ++received;
            onTime += (alert.serverRx - alert.generated).GetSeconds() <= deadline;
        }
    }
    std::cout << "CONTROLLED_RESULT,generated=" << alerts.size()
              << ",transmissions=" << transmissions << ",received=" << received
              << ",onTime=" << onTime << ",pdr=" << 100.0 * received / nDevices
              << ",deadlineDelivery=" << 100.0 * onTime / nDevices << '\n';
    Simulator::Destroy();
    // Packet loss is a valid experiment outcome, not an execution failure.
    return alerts.size() == nDevices ? 0 : 1;
}
