#ifndef WORKER_SENSOR_PACKET_H
#define WORKER_SENSOR_PACKET_H

#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <stdexcept>

/** Version-1 application payload; values are illustrative, not clinical decisions. */
struct WorkerSensorPacket
{
    static constexpr std::size_t SIZE = 22;
    using Bytes = std::array<uint8_t, SIZE>;
    using Readings = std::array<std::optional<double>, 5>;
    uint8_t version{1};      //!< Format version.
    uint8_t validity{0};     //!< Bits 0-4: temperature, humidity, CO, SpO2, heart rate.
    uint16_t worker{0};      //!< Worker identity.
    uint32_t sequence{0};    //!< Sample sequence number.
    uint32_t generatedMs{0}; //!< Milliseconds since simulation/session start.
    int16_t temperature{0};  //!< Degrees Celsius multiplied by 100.
    uint16_t humidity{0};    //!< Relative humidity percent multiplied by 100.
    uint16_t co{0};          //!< CO concentration in ppm multiplied by 10.
    uint16_t spo2{0};        //!< SpO2 percent multiplied by 100.
    uint16_t heartRate{0};   //!< Heart rate in bpm multiplied by 10.

    /** @param index Sensor index 0-4. @return Whether that sensor is valid. */
    bool Valid(std::size_t index) const
    {
        return index < 5 && (validity & (1u << index));
    }

    /** Reject unknown versions, reserved flags and non-canonical invalid fields. */
    void Check() const
    {
        if (version != 1 || (validity & 0xe0) || humidity > 10000 || spo2 > 10000)
        {
            throw std::invalid_argument("Invalid sensor packet version, flags or percentage");
        }
        const std::array<int32_t, 5> raw{temperature, humidity, co, spo2, heartRate};
        for (std::size_t i = 0; i < raw.size(); ++i)
        {
            if (!Valid(i) && raw[i] != 0)
            {
                throw std::invalid_argument("Invalid sensor must have canonical zero storage");
            }
        }
    }

    /** @return Decoded physical values; missing/invalid sensors remain nullopt. */
    Readings Values() const
    {
        Check();
        Readings values;
        const std::array<double, 5> raw{static_cast<double>(temperature),
                                        static_cast<double>(humidity),
                                        static_cast<double>(co),
                                        static_cast<double>(spo2),
                                        static_cast<double>(heartRate)};
        const std::array<double, 5> scales{100, 100, 10, 100, 10};
        for (std::size_t i = 0; i < values.size(); ++i)
        {
            if (Valid(i))
            {
                values[i] = raw[i] / scales[i];
            }
        }
        return values;
    }

    /**
     * Encode readings with rounding to the documented wire precision.
     * @param id Worker ID.
     * @param seq Sample sequence.
     * @param ms Generation timestamp in session milliseconds.
     * @param values Temperature, humidity, CO ppm, SpO2 and heart rate.
     * @return Validated packet fields.
     */
    static WorkerSensorPacket FromValues(uint16_t id,
                                         uint32_t seq,
                                         uint32_t ms,
                                         const Readings& values)
    {
        WorkerSensorPacket p;
        p.worker = id;
        p.sequence = seq;
        p.generatedMs = ms;
        const std::array<double, 5> scales{100, 100, 10, 100, 10};
        const std::array<double, 5> minimum{-32768, 0, 0, 0, 0};
        const std::array<double, 5> maximum{32767, 10000, 65535, 10000, 65535};
        std::array<int32_t, 5> raw{};
        for (std::size_t i = 0; i < values.size(); ++i)
        {
            if (!values[i])
            {
                continue;
            }
            const double scaled = *values[i] * scales[i];
            if (!std::isfinite(scaled) || scaled < minimum[i] || scaled > maximum[i])
            {
                throw std::invalid_argument("Sensor value outside wire range");
            }
            raw[i] = static_cast<int32_t>(std::llround(scaled));
            p.validity |= 1u << i;
        }
        p.temperature = static_cast<int16_t>(raw[0]);
        p.humidity = static_cast<uint16_t>(raw[1]);
        p.co = static_cast<uint16_t>(raw[2]);
        p.spo2 = static_cast<uint16_t>(raw[3]);
        p.heartRate = static_cast<uint16_t>(raw[4]);
        p.Check();
        return p;
    }

    /** @return Exactly 22 bytes, with multi-byte fields in network byte order. */
    Bytes Encode() const
    {
        Check();
        Bytes bytes{};
        bytes[0] = version;
        bytes[1] = validity;
        const auto put16 = [&](std::size_t at, uint16_t value) {
            bytes[at] = value >> 8;
            bytes[at + 1] = value & 0xff;
        };
        const auto put32 = [&](std::size_t at, uint32_t value) {
            for (int i = 3; i >= 0; --i)
            {
                bytes[at + 3 - i] = (value >> (8 * i)) & 0xff;
            }
        };
        put16(2, worker);
        put32(4, sequence);
        put32(8, generatedMs);
        put16(12, static_cast<uint16_t>(temperature));
        put16(14, humidity);
        put16(16, co);
        put16(18, spo2);
        put16(20, heartRate);
        return bytes;
    }

    /**
     * @param bytes Application bytes after removal of radio/MAC framing.
     * @param size Number of available bytes; must equal SIZE.
     * @return Validated decoded packet.
     */
    static WorkerSensorPacket Decode(const uint8_t* bytes, std::size_t size)
    {
        if (!bytes || size != SIZE)
        {
            throw std::invalid_argument("Sensor payload must contain exactly 22 bytes");
        }
        const auto get16 = [&](std::size_t at) {
            return static_cast<uint16_t>((static_cast<uint16_t>(bytes[at]) << 8) | bytes[at + 1]);
        };
        const auto get32 = [&](std::size_t at) {
            uint32_t value = 0;
            for (std::size_t i = 0; i < 4; ++i)
            {
                value = (value << 8) | bytes[at + i];
            }
            return value;
        };
        WorkerSensorPacket p;
        p.version = bytes[0];
        p.validity = bytes[1];
        p.worker = get16(2);
        p.sequence = get32(4);
        p.generatedMs = get32(8);
        const int32_t signedTemperature = get16(12) >= 32768 ? get16(12) - 65536 : get16(12);
        p.temperature = static_cast<int16_t>(signedTemperature);
        p.humidity = get16(14);
        p.co = get16(16);
        p.spo2 = get16(18);
        p.heartRate = get16(20);
        p.Check();
        return p;
    }
};

#endif
