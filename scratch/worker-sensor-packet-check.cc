/* Codec and ns-3 framing checks; no nodes, channel or Simulator::Run. */
#include "worker-sensor-packet.h"

#include "ns3/core-module.h"
#include "ns3/lorawan-module.h"
#include "ns3/network-module.h"

#include <iostream>
#include <limits>
#include <stdexcept>

using namespace ns3;
using namespace ns3::lorawan;

/** Fail even in release builds where standard assert may be disabled. */
void
Check(bool ok, const char* description)
{
    if (!ok)
    {
        throw std::runtime_error(description);
    }
}

/** Require malformed input rejection. */
template <typename F>
void
Reject(F operation)
{
    bool rejected = false;
    try
    {
        operation();
    }
    catch (const std::invalid_argument&)
    {
        rejected = true;
    }
    Check(rejected, "Expected invalid input rejection");
}

/** Check exact bytes, signed values, validity, boundaries and MAC framing. */
int
main()
{
    try
    {
        const auto original =
            WorkerSensorPacket::FromValues(3, 12, 1000, {25.34, 45.67, 25.3, 97.5, 72.3});
        const auto bytes = original.Encode();
        const WorkerSensorPacket::Bytes expected{1,   31, 0,   3,  0,   0, 0,   12, 0,  0, 3,
                                                 232, 9,  230, 17, 215, 0, 253, 38, 22, 2, 211};
        Check(bytes == expected, "Known network-byte-order vector mismatch");
        const auto decoded = WorkerSensorPacket::Decode(bytes.data(), bytes.size());
        Check(decoded.Encode() == expected, "Round trip mismatch");
        Check(decoded.worker == 3 && decoded.sequence == 12 && decoded.generatedMs == 1000,
              "Metadata mismatch");
        Check(decoded.Values()[2].value() == 25.3, "CO ppm scale mismatch");
        auto negative = WorkerSensorPacket::FromValues(0, 0, 0, {-12.34, 0, 0, 0, 0});
        Check(negative.Encode()[12] == 0xfb && negative.Encode()[13] == 0x2e,
              "Signed temperature encoding");
        Check(WorkerSensorPacket::Decode(negative.Encode().data(), 22).temperature == -1234,
              "Signed temperature decoding");
        auto readings = original.Values();
        readings[3].reset();
        const auto invalid = WorkerSensorPacket::FromValues(3, 12, 1000, readings);
        Check(invalid.validity == 23 && !invalid.Values()[3] && invalid.spo2 == 0,
              "Invalid sensor becomes a false valid zero");
        const auto zero = WorkerSensorPacket::FromValues(0, 0, 0, {0, 0, 0, 0, 0});
        Check(zero.validity == 31 && zero.Values()[3].has_value(), "Valid zero was lost");
        const auto bounds = WorkerSensorPacket::FromValues(65535,
                                                           UINT32_MAX,
                                                           UINT32_MAX,
                                                           {-327.68, 100, 6553.5, 100, 6553.5});
        Check(WorkerSensorPacket::Decode(bounds.Encode().data(), 22).Encode() == bounds.Encode(),
              "Boundary round trip");
        Reject([&] { WorkerSensorPacket::Decode(bytes.data(), 21); });
        Reject([&] { WorkerSensorPacket::Decode(bytes.data(), 23); });
        Reject([&] { WorkerSensorPacket::Decode(nullptr, 22); });
        auto bad = bytes;
        bad[0] = 2;
        Reject([&] { WorkerSensorPacket::Decode(bad.data(), 22); });
        bad = bytes;
        bad[1] |= 32;
        Reject([&] { WorkerSensorPacket::Decode(bad.data(), 22); });
        bad = bytes;
        bad[1] = 0;
        Reject([&] { WorkerSensorPacket::Decode(bad.data(), 22); });
        Reject([] { WorkerSensorPacket::FromValues(0, 0, 0, {0, 100.01, 0, 0, 0}); });
        Reject([] { WorkerSensorPacket::FromValues(0, 0, 0, {0, 0, 0, 100.01, 0}); });
        Reject([] { WorkerSensorPacket::FromValues(0, 0, 0, {0, 0, -1, 0, 0}); });
        Reject([] {
            WorkerSensorPacket::FromValues(0,
                                           0,
                                           0,
                                           {std::numeric_limits<double>::quiet_NaN(), 0, 0, 0, 0});
        });
        Reject([] {
            WorkerSensorPacket::FromValues(0,
                                           0,
                                           0,
                                           {0, 0, std::numeric_limits<double>::infinity(), 0, 0});
        });
        // Exercise real ns-3 packet headers, not a duplicate header-size formula.
        auto packet = Create<Packet>(bytes.data(), bytes.size());
        LoraFrameHeader frame;
        frame.SetAsUplink();
        frame.SetFPort(1);
        LorawanMacHeader mac;
        mac.SetFType(LorawanMacHeader::UNCONFIRMED_DATA_UP);
        packet->AddHeader(frame);
        packet->AddHeader(mac);
        Check(packet->GetSize() == 31, "Current model frame must be 22+9 bytes");
        auto application = packet->Copy();
        LorawanMacHeader rxMac;
        LoraFrameHeader rxFrame;
        rxFrame.SetAsUplink();
        application->RemoveHeader(rxMac);
        application->RemoveHeader(rxFrame);
        WorkerSensorPacket::Bytes received{};
        application->CopyData(received.data(), received.size());
        Check(application->GetSize() == 22 && received == expected && rxMac.IsUplink() &&
                  rxFrame.GetFPort() == 1,
              "MAC frame removal failed");
        std::cout
            << "PASS: exact 22-byte vector, signed encoding, CO scale, validity/zero distinction, "
               "boundaries, malformed inputs, and actual ns-3 framing round trip\n";
        std::cout << "DECODED,worker=" << decoded.worker << ",sequence=" << decoded.sequence
                  << ",temperatureC=" << *decoded.Values()[0]
                  << ",humidityPct=" << *decoded.Values()[1] << ",coPpm=" << *decoded.Values()[2]
                  << ",spo2Pct=" << *decoded.Values()[3] << ",heartBpm=" << *decoded.Values()[4]
                  << '\n';
        return 0;
    }
    catch (const std::exception& error)
    {
        std::cerr << "FAIL: " << error.what() << '\n';
        return 1;
    }
}
