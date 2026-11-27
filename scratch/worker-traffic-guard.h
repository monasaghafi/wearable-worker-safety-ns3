#ifndef WORKER_TRAFFIC_GUARD_H
#define WORKER_TRAFFIC_GUARD_H

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <stdexcept>

namespace ns3
{

/** Result of one ordinary-send admission attempt. */
enum class NormalAdmission
{
    ALLOW,
    EMERGENCY_PRIORITY,
    MAC_NOT_READY,
    INVALID_ESTIMATE,
    BAND_RECOVERY_LIMIT
};

/**
 * Local ordinary-traffic admission with independent priority and budget controls.
 * No future emergency time is used. Rejected ordinary attempts are skipped, not queued.
 * A recovery limit bounds a modeled one-send sub-band cost, not delivery probability.
 */
class WorkerTrafficGuard
{
  public:
    /**
     * @param priority Enable holding ordinary traffic after local alert generation.
     * @param budget Enable the conservative one-send sub-band recovery limit.
     * @param recoveryLimit Maximum accepted airtime/duty-cycle interval in seconds.
     */
    WorkerTrafficGuard(bool priority, bool budget, double recoveryLimit)
        : m_priority(priority),
          m_budget(budget),
          m_recoveryLimit(recoveryLimit)
    {
        if (!std::isfinite(recoveryLimit) || recoveryLimit < 0)
        {
            throw std::invalid_argument("Invalid ordinary-band recovery limit");
        }
    }

    /**
     * Record an alert when it is actually generated, without advance knowledge.
     * @param now Current local time in seconds.
     * @param deadline Relative alert deadline in seconds.
     */
    void BeginEmergency(double now, double deadline)
    {
        if (!std::isfinite(now) || !std::isfinite(deadline) || deadline <= 0)
        {
            throw std::invalid_argument("Invalid emergency timing");
        }
        ++m_pending;
        m_holdUntil = std::max(m_holdUntil, now + deadline);
    }

    /** Record a first MAC transmission; this does not assume server receipt. */
    void NoteEmergencyTransmission()
    {
        if (m_pending > 0)
        {
            --m_pending;
        }
    }

    /**
     * Decide ordinary admission from local state and a read-only MAC estimate.
     * @param now Current local time in seconds.
     * @param ready Whether the ordinary packet can be sent immediately.
     * @param valid Whether its airtime/recovery estimate is compatible.
     * @param recovery Estimated worst candidate-band recovery in seconds.
     * @return The admission decision; only ALLOW authorizes the MAC attempt.
     */
    NormalAdmission Decide(double now, bool ready, bool valid, double recovery) const
    {
        if (m_priority && (m_pending > 0 || now < m_holdUntil))
        {
            return NormalAdmission::EMERGENCY_PRIORITY;
        }
        if (!m_budget)
        {
            return NormalAdmission::ALLOW;
        }
        if (!valid || !std::isfinite(recovery) || recovery < 0)
        {
            return NormalAdmission::INVALID_ESTIMATE;
        }
        if (!ready)
        {
            return NormalAdmission::MAC_NOT_READY;
        }
        return recovery <= m_recoveryLimit ? NormalAdmission::ALLOW
                                           : NormalAdmission::BAND_RECOVERY_LIMIT;
    }

  private:
    bool m_priority;        //!< Hold ordinary traffic during a locally known emergency.
    bool m_budget;          //!< Apply the one-send sub-band recovery cap.
    double m_recoveryLimit; //!< Configured cap; it is not a guaranteed network delay.
    uint32_t m_pending{0};  //!< Alerts not yet observed at their first MAC transmission.
    double m_holdUntil{0};  //!< End of the most recently generated emergency window.
};

/**
 * Return a stable log label for an admission decision.
 * @param decision The admission result.
 * @return ASCII log label.
 */
inline const char*
NormalAdmissionName(NormalAdmission decision)
{
    switch (decision)
    {
    case NormalAdmission::ALLOW:
        return "ALLOW";
    case NormalAdmission::EMERGENCY_PRIORITY:
        return "EMERGENCY_PRIORITY";
    case NormalAdmission::MAC_NOT_READY:
        return "MAC_NOT_READY";
    case NormalAdmission::INVALID_ESTIMATE:
        return "INVALID_ESTIMATE";
    case NormalAdmission::BAND_RECOVERY_LIMIT:
        return "BAND_RECOVERY_LIMIT";
    }
    return "UNKNOWN";
}

} // namespace ns3
#endif
