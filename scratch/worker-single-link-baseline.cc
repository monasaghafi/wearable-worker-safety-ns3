/* Controlled one-packet uplink. Run explicitly to collect a baseline observation. */
#include "ns3/core-module.h"
#include "ns3/lorawan-module.h"
#include "ns3/mobility-module.h"
#include "ns3/network-module.h"
#include "ns3/point-to-point-module.h"

#include <cmath>
#include <iomanip>
#include <iostream>

using namespace ns3;
using namespace ns3::lorawan;

namespace
{
Time generated;
Time firstTx = Seconds(-1);
Time gatewayRx = Seconds(-1);
Time serverRx = Seconds(-1);
uint64_t alertUid;
uint32_t transmissions = 0;

/** Record the only offered packet and submit it without application jitter. */
void
SendAlert(Ptr<EndDeviceLorawanMac> mac, uint32_t bytes)
{
    auto packet = Create<Packet>(bytes);
    alertUid = packet->GetUid();
    generated = Simulator::Now();
    std::cout << "GENERATED,time=" << generated.GetSeconds() << ",uid=" << alertUid << '\n';
    mac->Send(packet);
}

/** Record first MAC transmission of the tagged-by-UID baseline packet. */
void
OnTransmission(Ptr<const Packet> packet)
{
    if (packet->GetUid() == alertUid)
    {
        ++transmissions;
        if (firstTx.IsNegative())
        {
            firstTx = Simulator::Now();
        }
        std::cout << "MAC_TX,time=" << Simulator::Now().GetSeconds()
                  << ",phy_bytes=" << packet->GetSize() << '\n';
    }
}

/** Record successful gateway reception of the baseline packet. */
void
OnGateway(Ptr<const Packet> packet)
{
    if (packet->GetUid() == alertUid && gatewayRx.IsNegative())
    {
        gatewayRx = Simulator::Now();
    }
}

/** Record successful server reception of the baseline packet. */
void
OnServer(Ptr<const Packet> packet)
{
    if (packet->GetUid() == alertUid && serverRx.IsNegative())
    {
        serverRx = Simulator::Now();
    }
}
} // namespace

/** Build one idle device, one gateway and one server; offer exactly one packet. */
int
main(int argc, char* argv[])
{
    uint32_t payloadBytes = 10;
    uint32_t sf = 7;
    double distanceMeters = 10;
    CommandLine cmd(__FILE__);
    cmd.AddValue("payloadBytes", "Application bytes, excluding modeled headers", payloadBytes);
    cmd.AddValue("sf", "Spreading factor from 7 to 12 at 125 kHz", sf);
    cmd.AddValue("distance", "Device-gateway distance in meters (1 to 100)", distanceMeters);
    cmd.Parse(argc, argv);
    NS_ABORT_MSG_IF(sf < 7 || sf > 12 || payloadBytes < 1 || payloadBytes > 50,
                    "Require SF7-SF12 and application payload 1-50 bytes");
    NS_ABORT_MSG_IF(!std::isfinite(distanceMeters) || distanceMeters < 1 || distanceMeters > 100,
                    "Require finite distance between 1 and 100 meters");

    NodeContainer devices;
    devices.Create(1);
    NodeContainer gateways;
    gateways.Create(1);
    MobilityHelper mobility;
    mobility.SetMobilityModel("ns3::ConstantPositionMobilityModel");
    mobility.Install(devices);
    mobility.Install(gateways);
    devices.Get(0)->GetObject<MobilityModel>()->SetPosition(Vector(distanceMeters, 0, 0));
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
    auto device = DynamicCast<LoraNetDevice>(devices.Get(0)->GetDevice(0));
    auto deviceMac = DynamicCast<EndDeviceLorawanMac>(device->GetMac());
    deviceMac->SetDataRate(static_cast<uint8_t>(12 - sf));
    NS_ABORT_MSG_IF(
        !deviceMac->TraceConnectWithoutContext("SentNewPacket", MakeCallback(&OnTransmission)),
        "Cannot connect TX trace");
    auto gateway = DynamicCast<LoraNetDevice>(gateways.Get(0)->GetDevice(0));
    NS_ABORT_MSG_IF(
        !gateway->GetMac()->TraceConnectWithoutContext("ReceivedPacket", MakeCallback(&OnGateway)),
        "Cannot connect gateway RX trace");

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

    Time airtime;
    Time recovery;
    NS_ABORT_MSG_IF(
        !deviceMac->EstimateDutyCycleImpact(Create<Packet>(payloadBytes), airtime, recovery),
        "Cannot estimate packet airtime");
    std::cout << std::fixed << std::setprecision(9)
              << "BASELINE_CONFIG,devices=1,gateways=1,payloadBytes=" << payloadBytes
              << ",sf=" << sf << ",bandwidth=125000,distance=" << distanceMeters
              << ",predictedAirtime=" << airtime.GetSeconds()
              << ",backhaulDelay=0.002,backgroundPackets=0\n";
    Simulator::Schedule(Seconds(1), &SendAlert, deviceMac, payloadBytes);
    Simulator::Stop(Seconds(5));
    Simulator::Run();
    const bool received = !serverRx.IsNegative();
    std::cout << "BASELINE_RESULT,received=" << received << ",transmissions=" << transmissions;
    if (received)
    {
        std::cout << ",deviceWait=" << (firstTx - generated).GetSeconds()
                  << ",txToGateway=" << (gatewayRx - firstTx).GetSeconds()
                  << ",gatewayToServer=" << (serverRx - gatewayRx).GetSeconds()
                  << ",generationToServer=" << (serverRx - generated).GetSeconds();
    }
    std::cout << '\n';
    Simulator::Destroy();
    return received && transmissions == 1 ? 0 : 1;
}
