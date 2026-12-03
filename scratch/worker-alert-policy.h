#ifndef WORKER_ALERT_POLICY_H
#define WORKER_ALERT_POLICY_H

#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace ns3
{

/** Application scheduling decision, measured from alert generation in seconds. */
struct WorkerAlertDecision
{
    double earliest;         //!< Weighted application interval start; MAC checks remain separate.
    double spreadWindow;     //!< Available intentional randomization interval.
    double offset;           //!< Selected application submission delay.
    bool deadlineInfeasible; //!< Current earliest estimate exceeds the reserved deadline.
};

/**
 * Choose submission time using only a configured deadline and a local MAC snapshot.
 *
 * This does not reserve radio resources, change MAC legality, or guarantee receipt.
 * An infeasible alert is still submitted as best effort; the MAC enforces legality.
 * The reserve is a tunable budget, not an inferred or guaranteed network delay.
 *
 * @param window Maximum configured jitter interval in seconds.
 * @param deadline Relative alert receipt deadline in seconds, strictly positive.
 * @param reserve Configured post-submission delay budget in seconds.
 * @param eligibility Current MAC wait estimate in seconds.
 * @param uniformDraw Reproducible uniform draw in [0, 1].
 * @param deadlineAware Limit jitter by remaining deadline budget.
 * @param eligibilityAware Begin the interval at the current MAC wait estimate.
 * @param jitterEnabled Enable application randomization.
 * @param eligibilityWeight Fraction of the local wait used for application scheduling.
 * @return Scheduling decision in seconds from generation.
 */
inline WorkerAlertDecision
SelectWorkerAlertOffset(double window,
                        double deadline,
                        double reserve,
                        double eligibility,
                        double uniformDraw,
                        bool deadlineAware,
                        bool eligibilityAware,
                        bool jitterEnabled,
                        double eligibilityWeight = 1.0)
{
    if (!std::isfinite(window) || !std::isfinite(deadline) || !std::isfinite(reserve) ||
        !std::isfinite(eligibility) || !std::isfinite(uniformDraw) || window < 0 || deadline <= 0 ||
        reserve < 0 || eligibility < 0 || uniformDraw < 0 || uniformDraw > 1 ||
        !std::isfinite(eligibilityWeight) || eligibilityWeight < 0 || eligibilityWeight > 1)
    {
        throw std::invalid_argument("Invalid worker alert scheduling input");
    }
    // This is an application offset, not permission to transmit early. The MAC
    // still enforces the full legal wait when the packet is submitted.
    const double earliest = eligibilityAware ? eligibilityWeight * eligibility : 0.0;
    const double slack = std::max(0.0, deadline - reserve - earliest);
    const double available = deadlineAware ? std::min(window, slack) : window;
    const double spreadWindow = jitterEnabled ? available : 0.0;
    return {earliest,
            spreadWindow,
            earliest + uniformDraw * spreadWindow,
            deadlineAware && (eligibilityAware ? eligibility : 0.0) + reserve > deadline};
}

} // namespace ns3
#endif
