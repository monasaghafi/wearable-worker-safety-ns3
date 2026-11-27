#ifndef WORKER_ALERT_TAG_H
#define WORKER_ALERT_TAG_H

#include "ns3/tag.h"
#include "ns3/nstime.h"

namespace ns3
{
/** Simulator-only alert identity and timestamps; adds no radio payload bytes. */
class WorkerAlertTag : public Tag
{
  public:
    /** @return Registered metadata type. */
    static TypeId GetTypeId()
    {
        static TypeId tid = TypeId("ns3::WorkerAlertTag")
                                .SetParent<Tag>()
                                .AddConstructor<WorkerAlertTag>();
        return tid;
    }
    TypeId GetInstanceTypeId() const override { return GetTypeId(); }
    uint32_t GetSerializedSize() const override { return 24; }
    void Serialize(TagBuffer buffer) const override
    {
        buffer.WriteU32(alertId);
        buffer.WriteU32(worker);
        buffer.WriteU64(generatedNs);
        buffer.WriteU64(submitNs);
    }
    void Deserialize(TagBuffer buffer) override
    {
        alertId = buffer.ReadU32();
        worker = buffer.ReadU32();
        generatedNs = buffer.ReadU64();
        submitNs = buffer.ReadU64();
    }
    void Print(std::ostream& os) const override
    {
        os << "alertId=" << alertId << ",worker=" << worker;
    }
    uint32_t alertId{0};    //!< Unique alert identifier within one simulation run.
    uint32_t worker{0};     //!< Worker node index.
    uint64_t generatedNs{0}; //!< Actual application generation timestamp in ns.
    uint64_t submitNs{0};  //!< Planned MAC submission timestamp in ns.
};
} // namespace ns3
#endif
