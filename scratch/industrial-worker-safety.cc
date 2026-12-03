/*
 * This script simulates a complex scenario with multiple gateways and end
 * devices. The metric of interest for this script is the throughput of the
 * network.
 */

#include "worker-alert-policy.h"
#include "worker-alert-tag.h"
#include "worker-traffic-guard.h"

#include "ns3/buildings-module.h"
#include "ns3/core-module.h"
#include "ns3/lorawan-module.h"
#include "ns3/mobility-helper.h"
#include "ns3/point-to-point-helper.h"

#include <algorithm>
#include <cmath>
#include <iomanip>
#include <memory>
#include <vector>

using namespace ns3;
using namespace lorawan;

NS_LOG_COMPONENT_DEFINE("ComplexLorawanNetworkExample");

// Network settings
int nDevices = 200;                 //!< Number of end device nodes to create
int nGateways = 1;                  //!< Number of gateway nodes to create
double radiusMeters = 6400;         //!< Radius (m) of the deployment
double simulationTimeSeconds = 600; //!< Scenario duration (s) in simulated time

// Channel model
bool realisticChannelModel = false; //!< Whether to use a more realistic channel model with
                                    //!< Buildings and correlated shadowing

int appPeriodSeconds = 600; //!< Duration (s) of the inter-transmission time of end devices

// Output control
bool printBuildingInfo = true; //!< Whether to print building information

std::vector<std::shared_ptr<WorkerTrafficGuard>>
    workerTrafficGuards;              //!< Per-device local controls.
double workerEmergencyDeadline = 5.0; //!< Relative deadline, not a future event timestamp.

/** Log offered periodic packets so rejected ordinary traffic remains visible. */
static void
LogPeriodicGenerated(uint32_t worker, Ptr<const Packet> packet)
{
    std::cout << "PERIODIC_GENERATED,uid=" << packet->GetUid() << ",worker=" << worker
              << ",time=" << Simulator::Now().GetSeconds() << ",size=" << packet->GetSize()
              << ",messageType=PERIODIC" << std::endl;
}

/** Admit an ordinary attempt or record its explicit rejection; alerts bypass the gate. */
static bool
AdmitWorkerTransmission(std::shared_ptr<WorkerTrafficGuard> guard,
                        EndDeviceLorawanMac* mac,
                        uint32_t worker,
                        bool budgetEnabled,
                        Ptr<const Packet> packet)
{
    WorkerAlertTag tag;
    if (packet->PeekPacketTag(tag))
    {
        return true;
    }
    const double now = Simulator::Now().GetSeconds();
    auto decision = guard->Decide(now, true, true, 0);
    Time wait;
    Time airtime;
    Time recovery;
    bool valid = false;
    if (decision != NormalAdmission::EMERGENCY_PRIORITY && budgetEnabled)
    {
        valid = mac->ValidatePacketForSend(packet, wait, false) &&
                mac->EstimateDutyCycleImpact(packet, airtime, recovery);
        decision =
            guard->Decide(now, valid && wait.IsZero(), valid, valid ? recovery.GetSeconds() : -1.0);
    }
    const bool allowed = decision == NormalAdmission::ALLOW;
    std::cout << "NORMAL_ADMISSION,uid=" << packet->GetUid() << ",worker=" << worker
              << ",time=" << now << ",allowed=" << allowed
              << ",reason=" << NormalAdmissionName(decision)
              << ",estimatedAirTime=" << (valid ? airtime.GetSeconds() : -1.0)
              << ",estimatedBandRecovery=" << (valid ? recovery.GetSeconds() : -1.0)
              << ",messageType=PERIODIC" << std::endl;
    return allowed;
}

/** Append simulator-only identity, without changing on-air packet length. */
static void
LogAlertMetadata(Ptr<const Packet> packet)
{
    WorkerAlertTag tag;
    if (packet->PeekPacketTag(tag))
    {
        std::cout << ",messageType=EMERGENCY,alertId=" << tag.alertId << ",worker=" << tag.worker
                  << ",generatedTime=" << NanoSeconds(tag.generatedNs).GetSeconds()
                  << ",submitTime=" << NanoSeconds(tag.submitNs).GetSeconds();
    }
    else
    {
        std::cout << ",messageType=PERIODIC";
    }
}

/** Submit a previously generated alert after its intentional spread delay. */
static void
SubmitWorkerAlert(Ptr<LorawanMac> mac, Ptr<Packet> packet)
{
    std::cout << "ALERT_SUBMIT,uid=" << packet->GetUid()
              << ",time=" << Simulator::Now().GetSeconds();
    LogAlertMetadata(packet);
    std::cout << std::endl;
    mac->Send(packet);
}

/** Attach generation metadata and schedule this alert's application submission. */
static void
ScheduleGeneratedWorkerAlert(Ptr<LorawanMac> mac, Ptr<Packet> packet, uint32_t worker, Time offset)
{
    if (worker < workerTrafficGuards.size() && workerTrafficGuards[worker])
    {
        workerTrafficGuards[worker]->BeginEmergency(Simulator::Now().GetSeconds(),
                                                    workerEmergencyDeadline);
    }
    WorkerAlertTag tag;
    tag.alertId = worker;
    tag.worker = worker;
    tag.generatedNs = Simulator::Now().GetNanoSeconds();
    tag.submitNs = (Simulator::Now() + offset).GetNanoSeconds();
    packet->AddPacketTag(tag);
    std::cout << "ALERT_GENERATED,uid=" << packet->GetUid()
              << ",time=" << Simulator::Now().GetSeconds();
    LogAlertMetadata(packet);
    std::cout << std::endl;
    Simulator::Schedule(offset, &SubmitWorkerAlert, mac, packet);
}

/** Preserve the original fixed-window scheduling path and event ordering. */
static void
GenerateWorkerAlert(Ptr<LorawanMac> mac, uint32_t worker, Time offset)
{
    ScheduleGeneratedWorkerAlert(mac, Create<Packet>(10), worker, offset);
}

/** Tunable application controls, with independent switches for component studies. */
struct WorkerAlertPolicyConfig
{
    double window;         //!< Maximum application jitter in seconds.
    double deadline;       //!< Relative receipt deadline in seconds.
    double reserve;        //!< Configured post-submission budget in seconds.
    bool deadlineAware;    //!< Cap jitter using remaining deadline budget.
    bool eligibilityAware; //!< Query the current local MAC wait estimate.
    bool jitterEnabled;    //!< Enable randomization inside the available interval.
    double eligibilityWeight; //!< Fraction of local wait used by the application.
};

/** Generate an alert and decide its submission time from local state at that moment. */
static void
GenerateScheduledWorkerAlert(Ptr<LorawanMac> mac,
                             uint32_t worker,
                             double baseOffset,
                             WorkerAlertPolicyConfig config)
{
    Ptr<Packet> packet = Create<Packet>(10);
    Time wait;
    if (config.eligibilityAware)
    {
        auto endMac = DynamicCast<EndDeviceLorawanMac>(mac);
        NS_ABORT_MSG_IF(!endMac, "Worker alert policy requires an end-device MAC");
        // A query must not emit TX_WAIT events for a send that has not been attempted.
        const bool valid = endMac->ValidatePacketForSend(packet, wait, false);
        NS_ABORT_MSG_IF(!valid, "Worker alert is incompatible with current MAC parameters");
    }
    const double draw = config.window > 0 ? baseOffset / config.window : 0.0;
    const auto decision = SelectWorkerAlertOffset(config.window,
                                                  config.deadline,
                                                  config.reserve,
                                                  wait.GetSeconds(),
                                                  draw,
                                                  config.deadlineAware,
                                                  config.eligibilityAware,
                                                  config.jitterEnabled,
                                                  config.eligibilityWeight);
    ScheduleGeneratedWorkerAlert(mac, packet, worker, Seconds(decision.offset));
    std::cout << "POLICY_DECISION,uid=" << packet->GetUid()
              << ",time=" << Simulator::Now().GetSeconds()
              << ",eligibilityWait=" << wait.GetSeconds() << ",earliest=" << decision.earliest
              << ",spreadWindow=" << decision.spreadWindow << ",offset=" << decision.offset
              << ",uniformDraw=" << draw << ",deadline=" << config.deadline
              << ",reserve=" << config.reserve
              << ",eligibilityWeight=" << config.eligibilityWeight
              << ",deadlineInfeasible=" << decision.deadlineInfeasible;
    LogAlertMetadata(packet);
    std::cout << std::endl;
}

/** Log the two independently evaluated constraints for each postponed send. */
static void
LogTransmissionWait(Ptr<const Packet> packet, Time dutyWait, Time classWait)
{
    std::cout << "TX_WAIT,uid=" << packet->GetUid()
              << ",time=" << Simulator::Now().GetSeconds()
              << ",dutyWait=" << dutyWait.GetSeconds()
              << ",classWait=" << classWait.GetSeconds()
              << ",baseWait=" << Max(dutyWait, classWait).GetSeconds();
    LogAlertMetadata(packet);
    std::cout << std::endl;
}

static void
LogMacTransmission(Ptr<const Packet> packet)
{
    std::cout << "MAC_TX"
              << ",uid=" << packet->GetUid()
              << ",time=" << Simulator::Now().GetSeconds();
    LogAlertMetadata(packet);
    std::cout << std::endl;
}

static void
LogDutyCycleBlock(Ptr<const Packet> packet)
{
    std::cout << "DUTY_CYCLE_BLOCK"
              << ",uid=" << packet->GetUid() << ",time=" << std::fixed << std::setprecision(9)
              << Simulator::Now().GetSeconds();
    LogAlertMetadata(packet);
    std::cout << std::endl;
}
static void
LogGatewayReception(Ptr<const Packet> packet)
{
    std::cout << "GATEWAY_RX"
              << ",uid=" << packet->GetUid()
              << ",time=" << Simulator::Now().GetSeconds()
              ;
    LogAlertMetadata(packet);
    std::cout << ",size=" << packet->GetSize() << std::endl;
}

static void
LogPhyLoss(Ptr<const Packet> packet, uint32_t systemId)
{
    std::cout << "PHY_LOSS"
              << ",uid=" << packet->GetUid() << ",systemId=" << systemId
              << ",time=" << Simulator::Now().GetSeconds();
    LogAlertMetadata(packet);
    std::cout << std::endl;
}

static void
LogPhyFailure(std::string reason, Ptr<const Packet> packet, uint32_t systemId)
{
    std::cout << "PHY_FAILURE"
              << ",reason=" << reason << ",uid=" << packet->GetUid() << ",systemId=" << systemId
              << ",time=" << Simulator::Now().GetSeconds();
    LogAlertMetadata(packet);
    std::cout << std::endl;
}

static void
LogServerReception(Ptr<const Packet> packet)
{
    std::cout << "SERVER_RX"
              << ",uid=" << packet->GetUid()
              << ",time=" << std::fixed
              << std::setprecision(9)
              << Simulator::Now().GetSeconds()
              ;
    LogAlertMetadata(packet);
    std::cout << ",size=" << packet->GetSize() << std::endl;
}
int
main(int argc, char* argv[])
{
    uint32_t nEmergencyWorkers = 5;
    double emergencySpread = 0.0;
    std::string alertPolicy = "legacy";
    double emergencyDeadline = 5.0;
    double deliveryReserve = 0.0;
    bool deadlineAware = true;
    bool eligibilityAware = true;
    bool jitterEnabled = true;
    double eligibilityWeight = 1.0;
    bool emergencyPriority = false;
    bool normalBudgetGuard = false;
    double normalBlockBudget = 5.0;
    CommandLine cmd(__FILE__);
    cmd.AddValue("nDevices", "Number of end devices to include in the simulation", nDevices);
    cmd.AddValue("radius", "The radius (m) of the area to simulate", radiusMeters);
    cmd.AddValue("realisticChannel",
                 "Whether to use a more realistic channel model",
                 realisticChannelModel);
    cmd.AddValue("simulationTime", "The time (s) for which to simulate", simulationTimeSeconds);
    cmd.AddValue("appPeriod",
                 "The period in seconds to be used by periodically transmitting applications",
                 appPeriodSeconds);
    cmd.AddValue("print", "Whether or not to print building information", printBuildingInfo);
    cmd.AddValue("nEmergencyWorkers",
                 "Number of workers generating simultaneous emergency alerts",
                 nEmergencyWorkers);
    cmd.AddValue("emergencySpread",
                 "Random emergency transmission window in seconds",
                 emergencySpread);
    cmd.AddValue("alertPolicy", "Application alert scheduler: legacy or slack", alertPolicy);
    cmd.AddValue("emergencyDeadline", "Relative alert deadline in seconds", emergencyDeadline);
    cmd.AddValue("deliveryReserve", "Tunable post-submission budget in seconds", deliveryReserve);
    cmd.AddValue("deadlineAware", "Limit slack-policy jitter by the deadline", deadlineAware);
    cmd.AddValue("eligibilityAware",
                 "Use current local MAC wait in the slack policy",
                 eligibilityAware);
    cmd.AddValue("jitterEnabled", "Enable jitter in the slack policy", jitterEnabled);
    cmd.AddValue("eligibilityWeight", "Fraction of MAC wait used for application offset", eligibilityWeight);
    cmd.AddValue("emergencyPriority",
                 "Hold local ordinary traffic until the generated alert's deadline",
                 emergencyPriority);
    cmd.AddValue("normalBudgetGuard",
                 "Gate ordinary sends by modeled sub-band recovery",
                 normalBudgetGuard);
    cmd.AddValue("normalBlockBudget",
                 "Maximum ordinary airtime/duty-cycle interval in seconds",
                 normalBlockBudget);
    cmd.Parse(argc, argv);
    NS_ABORT_MSG_IF(!std::isfinite(eligibilityWeight) || eligibilityWeight < 0 || eligibilityWeight > 1,
                    "eligibilityWeight must be in [0,1]");
    NS_ABORT_MSG_IF(!std::isfinite(normalBlockBudget) || normalBlockBudget < 0,
                    "normalBlockBudget must be finite and non-negative");
    workerEmergencyDeadline = emergencyDeadline;
    workerTrafficGuards.clear();
    NS_ABORT_MSG_IF(alertPolicy != "legacy" && alertPolicy != "slack",
                    "alertPolicy must be legacy or slack");
    NS_ABORT_MSG_IF(
        !std::isfinite(emergencySpread) || emergencySpread < 0 ||
            !std::isfinite(emergencyDeadline) || emergencyDeadline <= 0 ||
            !std::isfinite(deliveryReserve) || deliveryReserve < 0,
        "Alert timing parameters must be finite and non-negative; deadline must be positive");
    std::cout << std::fixed << std::setprecision(9);
    std::cout << "RUN_CONFIG,seed=" << RngSeedManager::GetSeed()
              << ",run=" << RngSeedManager::GetRun() << ",nDevices=" << nDevices
              << ",nGateways=" << nGateways << ",radius=" << radiusMeters
              << ",simulationTime=" << simulationTimeSeconds << ",appPeriod=" << appPeriodSeconds
              << ",realisticChannel=" << realisticChannelModel
              << ",nEmergencyWorkers=" << nEmergencyWorkers
              << ",emergencySpread=" << emergencySpread << ",alertPolicy=" << alertPolicy
              << ",emergencyDeadline=" << emergencyDeadline
              << ",deliveryReserve=" << deliveryReserve << ",deadlineAware=" << deadlineAware
              << ",eligibilityAware=" << eligibilityAware << ",jitterEnabled=" << jitterEnabled
              << ",eligibilityWeight=" << eligibilityWeight
              << ",emergencyPriority=" << emergencyPriority
              << ",normalBudgetGuard=" << normalBudgetGuard
              << ",normalBlockBudget=" << normalBlockBudget << std::endl;

    // Set up logging
    LogComponentEnable("ComplexLorawanNetworkExample", LOG_LEVEL_ALL);
    // LogComponentEnable("LoraChannel", LOG_LEVEL_INFO);
    // LogComponentEnable("LoraPhy", LOG_LEVEL_ALL);
    // LogComponentEnable("EndDeviceLoraPhy", LOG_LEVEL_ALL);
    // LogComponentEnable("GatewayLoraPhy", LOG_LEVEL_ALL);
    // LogComponentEnable("LoraInterferenceHelper", LOG_LEVEL_ALL);
    // LogComponentEnable("LorawanMac", LOG_LEVEL_ALL);
    // LogComponentEnable("EndDeviceLorawanMac", LOG_LEVEL_ALL);
    // LogComponentEnable("ClassAEndDeviceLorawanMac", LOG_LEVEL_ALL);
    // LogComponentEnable("GatewayLorawanMac", LOG_LEVEL_ALL);
    // LogComponentEnable("LogicalLoraChannelHelper", LOG_LEVEL_ALL);
    // LogComponentEnable("LogicalLoraChannel", LOG_LEVEL_ALL);
    // LogComponentEnable("LoraHelper", LOG_LEVEL_ALL);
    // LogComponentEnable("LoraPhyHelper", LOG_LEVEL_ALL);
    // LogComponentEnable("LorawanMacHelper", LOG_LEVEL_ALL);
    // LogComponentEnable("PeriodicSenderHelper", LOG_LEVEL_ALL);
    // LogComponentEnable("PeriodicSender", LOG_LEVEL_ALL);
    // LogComponentEnable("LorawanMacHeader", LOG_LEVEL_ALL);
    // LogComponentEnable("LoraFrameHeader", LOG_LEVEL_ALL);
    // LogComponentEnable("NetworkScheduler", LOG_LEVEL_ALL);
    // LogComponentEnable("NetworkServer", LOG_LEVEL_ALL);
    // LogComponentEnable("NetworkStatus", LOG_LEVEL_ALL);
    // LogComponentEnable("NetworkController", LOG_LEVEL_ALL);

    /***********
     *  Setup  *
     ***********/

    // Create the time value from the period
    Time appPeriod = Seconds(appPeriodSeconds);

    // Mobility
    MobilityHelper mobility;
    mobility.SetPositionAllocator("ns3::UniformDiscPositionAllocator",
                                  "rho",
                                  DoubleValue(radiusMeters),
                                  "X",
                                  DoubleValue(0.0),
                                  "Y",
                                  DoubleValue(0.0));
    mobility.SetMobilityModel("ns3::ConstantPositionMobilityModel");

    /************************
     *  Create the channel  *
     ************************/

    // Create the lora channel object
    Ptr<LogDistancePropagationLossModel> loss = CreateObject<LogDistancePropagationLossModel>();
    loss->SetPathLossExponent(3.76);
    loss->SetReference(1, 7.7);

    if (realisticChannelModel)
    {
        // Create the correlated shadowing component
        Ptr<CorrelatedShadowingPropagationLossModel> shadowing =
            CreateObject<CorrelatedShadowingPropagationLossModel>();

        // Aggregate shadowing to the logdistance loss
        loss->SetNext(shadowing);

        // Add the effect to the channel propagation loss
        Ptr<BuildingPenetrationLoss> buildingLoss = CreateObject<BuildingPenetrationLoss>();

        shadowing->SetNext(buildingLoss);
    }

    Ptr<PropagationDelayModel> delay = CreateObject<ConstantSpeedPropagationDelayModel>();

    Ptr<LoraChannel> channel = CreateObject<LoraChannel>(loss, delay);

    /************************
     *  Create the helpers  *
     ************************/

    // Create the LoraPhyHelper
    LoraPhyHelper phyHelper = LoraPhyHelper();
    phyHelper.SetChannel(channel);

    // Create the LorawanMacHelper
    LorawanMacHelper macHelper = LorawanMacHelper();

    // Create the LoraHelper
    LoraHelper helper = LoraHelper();
    helper.EnablePacketTracking(); // Output filename
    // helper.EnableSimulationTimePrinting ();

    // Create the NetworkServerHelper
    NetworkServerHelper nsHelper = NetworkServerHelper();

    // Create the ForwarderHelper
    ForwarderHelper forHelper = ForwarderHelper();

    /************************
     *  Create End Devices  *
     ************************/

    // Create a set of nodes
    NodeContainer endDevices;
    endDevices.Create(nDevices);

    // Assign a mobility model to each node
    mobility.Install(endDevices);

    // Make it so that nodes are at a certain height > 0
    for (auto j = endDevices.Begin(); j != endDevices.End(); ++j)
    {
        Ptr<MobilityModel> mobility = (*j)->GetObject<MobilityModel>();
        Vector position = mobility->GetPosition();
        position.z = 1.2;
        mobility->SetPosition(position);
    }

    // Create the LoraNetDevices of the end devices
    uint8_t nwkId = 54;
    uint32_t nwkAddr = 1864;
    Ptr<LoraDeviceAddressGenerator> addrGen =
        CreateObject<LoraDeviceAddressGenerator>(nwkId, nwkAddr);

    // Create the LoraNetDevices of the end devices
    macHelper.SetAddressGenerator(addrGen);
    phyHelper.SetDeviceType(LoraPhyHelper::ED);
    macHelper.SetDeviceType(LorawanMacHelper::ED_A);
    helper.Install(phyHelper, macHelper, endDevices);

    // Now end devices are connected to the channel

    // Connect trace sources
    for (auto j = endDevices.Begin(); j != endDevices.End(); ++j)
    {
        Ptr<Node> node = *j;
        Ptr<LoraNetDevice> loraNetDevice = DynamicCast<LoraNetDevice>(node->GetDevice(0));
        Ptr<LoraPhy> phy = loraNetDevice->GetPhy();
    }

    /*********************
     *  Create Gateways  *
     *********************/

    // Create the gateway nodes (allocate them uniformly on the disc)
    NodeContainer gateways;
    gateways.Create(nGateways);

    Ptr<ListPositionAllocator> allocator = CreateObject<ListPositionAllocator>();
    // Make it so that nodes are at a certain height > 0
    allocator->Add(Vector(0.0, 0.0, 15.0));
    mobility.SetPositionAllocator(allocator);
    mobility.Install(gateways);

    // Create a netdevice for each gateway
    phyHelper.SetDeviceType(LoraPhyHelper::GW);
    macHelper.SetDeviceType(LorawanMacHelper::GW);
    helper.Install(phyHelper, macHelper, gateways);

    /**********************
     *  Handle buildings  *
     **********************/

    double xLength = 130;
    double deltaX = 32;
    double yLength = 64;
    double deltaY = 17;
    int gridWidth = 2 * radiusMeters / (xLength + deltaX);
    int gridHeight = 2 * radiusMeters / (yLength + deltaY);
    if (!realisticChannelModel)
    {
        gridWidth = 0;
        gridHeight = 0;
    }
    Ptr<GridBuildingAllocator> gridBuildingAllocator;
    gridBuildingAllocator = CreateObject<GridBuildingAllocator>();
    gridBuildingAllocator->SetAttribute("GridWidth", UintegerValue(gridWidth));
    gridBuildingAllocator->SetAttribute("LengthX", DoubleValue(xLength));
    gridBuildingAllocator->SetAttribute("LengthY", DoubleValue(yLength));
    gridBuildingAllocator->SetAttribute("DeltaX", DoubleValue(deltaX));
    gridBuildingAllocator->SetAttribute("DeltaY", DoubleValue(deltaY));
    gridBuildingAllocator->SetAttribute("Height", DoubleValue(6));
    gridBuildingAllocator->SetBuildingAttribute("NRoomsX", UintegerValue(2));
    gridBuildingAllocator->SetBuildingAttribute("NRoomsY", UintegerValue(4));
    gridBuildingAllocator->SetBuildingAttribute("NFloors", UintegerValue(2));
    gridBuildingAllocator->SetAttribute(
        "MinX",
        DoubleValue(-gridWidth * (xLength + deltaX) / 2 + deltaX / 2));
    gridBuildingAllocator->SetAttribute(
        "MinY",
        DoubleValue(-gridHeight * (yLength + deltaY) / 2 + deltaY / 2));
    BuildingContainer bContainer = gridBuildingAllocator->Create(gridWidth * gridHeight);

    BuildingsHelper::Install(endDevices);
    BuildingsHelper::Install(gateways);

    // Print the buildings
    if (printBuildingInfo)
    {
        std::ofstream myfile;
        myfile.open("buildings.txt");
        std::vector<Ptr<Building>>::const_iterator it;
        int j = 1;
        for (it = bContainer.Begin(); it != bContainer.End(); ++it, ++j)
        {
            Box boundaries = (*it)->GetBoundaries();
            myfile << "set object " << j << " rect from " << boundaries.xMin << ","
                   << boundaries.yMin << " to " << boundaries.xMax << "," << boundaries.yMax
                   << std::endl;
        }
        myfile.close();
    }

    /**********************************************
     *  Set up the end device's spreading factor  *
     **********************************************/

    LorawanMacHelper::SetSpreadingFactorsUp(endDevices, gateways, channel);
for (auto node = endDevices.Begin(); node != endDevices.End(); ++node)
{
    Ptr<LoraNetDevice> dev =
        DynamicCast<LoraNetDevice>((*node)->GetDevice(0));

    dev->GetMac()->TraceConnectWithoutContext(
        "SentNewPacket",
        MakeCallback(&LogMacTransmission));
    bool connected = dev->GetMac()->TraceConnectWithoutContext("CannotSendBecauseDutyCycle",
                                                               MakeCallback(&LogDutyCycleBlock));

    NS_ABORT_MSG_IF(!connected, "Cannot connect duty cycle trace");
    bool waitConnected = dev->GetMac()->TraceConnectWithoutContext(
        "TransmissionWaitComponents", MakeCallback(&LogTransmissionWait));
    NS_ABORT_MSG_IF(!waitConnected, "Cannot connect transmission wait components trace");
}
// Track successful packet receptions at gateways
for (auto gateway = gateways.Begin();
     gateway != gateways.End();
     ++gateway)
{
    Ptr<LoraNetDevice> dev =
        DynamicCast<LoraNetDevice>((*gateway)->GetDevice(0));

    dev->GetMac()->TraceConnectWithoutContext(
        "ReceivedPacket",
        MakeCallback(&LogGatewayReception));
}
    NS_LOG_DEBUG("Completed configuration");

    for (auto gateway = gateways.Begin(); gateway != gateways.End(); ++gateway)
    {
        Ptr<LoraNetDevice> dev = DynamicCast<LoraNetDevice>((*gateway)->GetDevice(0));

        Ptr<LoraPhy> phy = dev->GetPhy();

        bool connected = phy->TraceConnectWithoutContext("LostPacketBecauseInterference",
                                                         MakeCallback(&LogPhyLoss));

        for (auto gateway = gateways.Begin(); gateway != gateways.End(); ++gateway)
        {
            Ptr<LoraNetDevice> dev = DynamicCast<LoraNetDevice>((*gateway)->GetDevice(0));

            Ptr<LoraPhy> phy = dev->GetPhy();

            bool ok1 = phy->TraceConnectWithoutContext(
                "LostPacketBecauseInterference",
                MakeBoundCallback(&LogPhyFailure, std::string("INTERFERENCE")));

            bool ok2 = phy->TraceConnectWithoutContext(
                "LostPacketBecauseNoMoreReceivers",
                MakeBoundCallback(&LogPhyFailure, std::string("NO_MORE_RECEIVERS")));

            bool ok3 = phy->TraceConnectWithoutContext(
                "LostPacketBecauseUnderSensitivity",
                MakeBoundCallback(&LogPhyFailure, std::string("UNDER_SENSITIVITY")));

            bool ok4 = phy->TraceConnectWithoutContext(
                "NoReceptionBecauseTransmitting",
                MakeBoundCallback(&LogPhyFailure, std::string("GATEWAY_TRANSMITTING")));

            NS_ABORT_MSG_IF(!(ok1 && ok2 && ok3 && ok4), "Failed to connect PHY failure traces");
        }

        NS_ABORT_MSG_IF(!connected, "Could not connect interference trace");
    }

    /*********************************************
     *  Install applications on the end devices  *
     *********************************************/

    Time appStopTime = Seconds(simulationTimeSeconds);
    PeriodicSenderHelper appHelper = PeriodicSenderHelper();
    appHelper.SetPeriod(Seconds(appPeriodSeconds));
    appHelper.SetPacketSize(23);
    Ptr<RandomVariableStream> rv =
        CreateObjectWithAttributes<UniformRandomVariable>("Min",
                                                          DoubleValue(0),
                                                          "Max",
                                                          DoubleValue(10));
    ApplicationContainer appContainer = appHelper.Install(endDevices);

    workerTrafficGuards.resize(endDevices.GetN());
    for (uint32_t i = 0; i < endDevices.GetN(); ++i)
    {
        const bool connected = appContainer.Get(i)->TraceConnectWithoutContext(
            "GeneratedPacket",
            MakeBoundCallback(&LogPeriodicGenerated, i));
        NS_ABORT_MSG_IF(!connected, "Cannot observe offered ordinary traffic");
        if (emergencyPriority || normalBudgetGuard)
        {
            auto device = DynamicCast<LoraNetDevice>(endDevices.Get(i)->GetDevice(0));
            auto mac = DynamicCast<EndDeviceLorawanMac>(device->GetMac());
            NS_ABORT_MSG_IF(!mac, "Traffic guard requires an end-device MAC");
            auto guard = std::make_shared<WorkerTrafficGuard>(emergencyPriority,
                                                              normalBudgetGuard,
                                                              normalBlockBudget);
            workerTrafficGuards[i] = guard;
            mac->SetSendAdmissionCallback(MakeBoundCallback(&AdmitWorkerTransmission,
                                                            guard,
                                                            PeekPointer(mac),
                                                            i,
                                                            normalBudgetGuard));
        }
    }

    appContainer.Start(Time(0));
    appContainer.Stop(appStopTime);

    /*********************************************
     * Multiple emergency alert applications
     *********************************************/

    NS_ABORT_MSG_IF(emergencySpread < 0.0, "emergencySpread must be non-negative");

    uint32_t actualEmergencyWorkers = std::min(nEmergencyWorkers, endDevices.GetN());

    Ptr<UniformRandomVariable> emergencyRng = CreateObject<UniformRandomVariable>();

    for (uint32_t i = 0; i < actualEmergencyWorkers; ++i)
    {
        double offset = 0.0;

        if (emergencySpread > 0.0)
        {
            offset = emergencyRng->GetValue(0.0, emergencySpread);
        }

        Time sendTime = Seconds(1200.0 + offset);

        Ptr<LoraNetDevice> dev =
            DynamicCast<LoraNetDevice>(endDevices.Get(i)->GetDevice(0));
        if (alertPolicy == "legacy")
        {
            Simulator::Schedule(Seconds(1200.0),
                                &GenerateWorkerAlert,
                                dev->GetMac(),
                                i,
                                Seconds(offset));
        }
        else
        {
            WorkerAlertPolicyConfig config{emergencySpread,
                                           emergencyDeadline,
                                           deliveryReserve,
                                           deadlineAware,
                                           eligibilityAware,
                                           jitterEnabled,
                                           eligibilityWeight};
            Simulator::Schedule(Seconds(1200.0),
                                &GenerateScheduledWorkerAlert,
                                dev->GetMac(),
                                i,
                                offset,
                                config);
        }

        std::cout << "EMERGENCY_SCHEDULE"
                  << ",worker=" << i << ",sendTime=" << sendTime.GetSeconds()
                  << ",scheduleKind=" << (alertPolicy == "legacy" ? "submission" : "base_draw")
                  << std::endl;
    }

    /**************************
     *  Create network server  *
     ***************************/

    // Create the network server node
    Ptr<Node> networkServer = CreateObject<Node>();

    // PointToPoint links between gateways and server
    PointToPointHelper p2p;
    p2p.SetDeviceAttribute("DataRate", StringValue("5Mbps"));
    p2p.SetChannelAttribute("Delay", StringValue("2ms"));
    // Store network server app registration details for later
    P2PGwRegistration_t gwRegistration;
    for (auto gw = gateways.Begin(); gw != gateways.End(); ++gw)
    {
        auto container = p2p.Install(networkServer, *gw);
        auto serverP2PNetDev = DynamicCast<PointToPointNetDevice>(container.Get(0));
        gwRegistration.emplace_back(serverP2PNetDev, *gw);
    }

    // Create a network server for the network
    nsHelper.SetGatewaysP2P(gwRegistration);
    nsHelper.SetEndDevices(endDevices);
ApplicationContainer serverApps =
    nsHelper.Install(networkServer);

Ptr<NetworkServer> server =
    DynamicCast<NetworkServer>(serverApps.Get(0));

NS_ABORT_MSG_IF(server == nullptr,
                "NetworkServer application not found");

server->TraceConnectWithoutContext(
    "ReceivedPacket",
    MakeCallback(&LogServerReception));
    // Create a forwarder for each gateway
    forHelper.Install(gateways);

    ////////////////
    // Simulation //
    ////////////////

    Simulator::Stop(appStopTime + Hours(1));

    NS_LOG_INFO("Running simulation...");
    Simulator::Run();

    Simulator::Destroy();

    ///////////////////////////
    // Print results to file //
    ///////////////////////////
    NS_LOG_INFO("Computing performance metrics...");

    LoraPacketTracker& tracker = helper.GetPacketTracker();
    std::cout << tracker.CountMacPacketsGlobally(Time(0), appStopTime + Hours(1)) << std::endl;

    return 0;
}
