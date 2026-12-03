#include "worker-traffic-guard.h"

#include <cassert>
#include <iostream>
#include <limits>

int
main()
{
    using ns3::NormalAdmission;
    using ns3::WorkerTrafficGuard;
    WorkerTrafficGuard priority(true, false, 5);
    assert(priority.Decide(1199, true, true, 100) == NormalAdmission::ALLOW);
    priority.BeginEmergency(1200, 5);
    assert(priority.Decide(1200, true, true, 0) == NormalAdmission::EMERGENCY_PRIORITY);
    assert(priority.Decide(1204.999, true, true, 0) == NormalAdmission::EMERGENCY_PRIORITY);
    // Admission resumes at the deadline even if the alert never transmits.
    assert(priority.Decide(1205, true, true, 0) == NormalAdmission::ALLOW);
    priority.BeginEmergency(1300, 5);
    priority.BeginEmergency(1303, 5);
    priority.BeginEmergency(1304, 1);
    assert(priority.Decide(1306, true, true, 0) == NormalAdmission::EMERGENCY_PRIORITY);
    assert(priority.Decide(1308, true, true, 0) == NormalAdmission::ALLOW);

    WorkerTrafficGuard budget(false, true, 5);
    assert(budget.Decide(0, true, true, 5) == NormalAdmission::ALLOW);
    assert(budget.Decide(0, true, true, 7.1936) == NormalAdmission::BAND_RECOVERY_LIMIT);
    assert(budget.Decide(0, false, true, 1) == NormalAdmission::MAC_NOT_READY);
    assert(budget.Decide(0, true, false, 0) == NormalAdmission::INVALID_ESTIMATE);
    assert(budget.Decide(0, true, true, std::numeric_limits<double>::infinity()) ==
           NormalAdmission::INVALID_ESTIMATE);
    WorkerTrafficGuard looser(false, true, 10);
    assert(looser.Decide(0, true, true, 7.1936) == NormalAdmission::ALLOW);

    WorkerTrafficGuard disabled(false, false, 0);
    disabled.BeginEmergency(1200, 5);
    assert(disabled.Decide(1201, false, false, -1) == NormalAdmission::ALLOW);

    WorkerTrafficGuard both(true, true, 5);
    both.BeginEmergency(1200, 5);
    assert(both.Decide(1201, true, true, 7) == NormalAdmission::EMERGENCY_PRIORITY);
    assert(both.Decide(1205, true, true, 7) == NormalAdmission::BAND_RECOVERY_LIMIT);
    bool invalid = false;
    try
    {
        WorkerTrafficGuard invalidGuard(true, true, -1);
    }
    catch (const std::invalid_argument&)
    {
        invalid = true;
    }
    assert(invalid);
    std::cout
        << "PASS: local activation, priority lifetime, independent controls, recovery boundaries\n";
}
