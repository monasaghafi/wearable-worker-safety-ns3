/* Read-only airtime calculation. This program creates no network or simulation. */
#include "ns3/core-module.h"
#include "ns3/lora-frame-header.h"
#include "ns3/lora-phy.h"
#include "ns3/lorawan-mac-header.h"

#include <iomanip>
#include <iostream>

using namespace ns3;
using namespace ns3::lorawan;

/** Print airtime for the current model and a four-byte MIC reference profile. */
int
main()
{
    LoraFrameHeader frame;
    frame.SetAsUplink();
    frame.SetFPort(1);
    LorawanMacHeader mac;
    const auto overhead = frame.GetSerializedSize() + mac.GetSerializedSize();
    std::cout << "profile,application_bytes,modeled_overhead_bytes,extra_mic_bytes,phy_bytes,"
                 "sf,bandwidth_hz,airtime_seconds,server_lower_bound_seconds\n";
    std::cout << std::fixed << std::setprecision(9);
    for (const uint32_t payload : {10u, 23u, 50u})
    {
        for (const uint32_t mic : {0u, 4u})
        {
            for (uint8_t sf = 7; sf <= 12; ++sf)
            {
                LoraTxParameters params;
                params.spreadingFactor = sf;
                params.bandwidthHz = 125000;
                params.codingRate = CodingRate::CR_4_5;
                params.preambleLenSymb = 8;
                params.implicitHeader = false;
                params.crcEnabled = true;
                params.lowDataRateOptimize = sf >= 11;
                const auto bytes = payload + overhead + mic;
                const double airtime = LoraPhy::GetTimeOnAir(bytes, params).GetSeconds();
                std::cout << (mic == 0 ? "current_model" : "mic_reference") << ',' << payload << ','
                          << overhead << ',' << mic << ',' << bytes << ','
                          << static_cast<unsigned>(sf) << ",125000," << airtime << ','
                          << airtime + 0.002 << '\n';
            }
        }
    }
    // The server bound adds the scenario's 2 ms backhaul propagation only.
    // It excludes serialization, radio propagation, waits, losses and inference.
    // The MIC reference is analytical; it does not modify existing simulations.
    return 0;
}
