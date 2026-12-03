#include "worker-alert-policy.h"

#include <cassert>
#include <cmath>
#include <iostream>
#include <limits>

int
main()
{
    using ns3::SelectWorkerAlertOffset;
    auto full = SelectWorkerAlertOffset(30, 5, 0.25, 1, 0.5, true, true, true);
    assert(std::abs(full.offset - 2.875) < 1e-12);
    assert(!full.deadlineInfeasible);
    auto impossible = SelectWorkerAlertOffset(30, 5, 0.25, 7, 0.5, true, true, true);
    assert(impossible.deadlineInfeasible && impossible.offset == 7);
    assert(SelectWorkerAlertOffset(30, 5, 0.25, 1, 0.5, false, true, true).offset == 16);
    assert(SelectWorkerAlertOffset(30, 5, 0.25, 1, 0.5, true, false, true).offset == 2.375);
    assert(SelectWorkerAlertOffset(30, 5, 0.25, 1, 0.5, true, true, false).offset == 1);
    assert(SelectWorkerAlertOffset(30, 5, 8, 0, 0.5, true, true, true).deadlineInfeasible);
    unsigned checks = 0;
    for (double deadline : {1.0, 5.0, 10.0})
    {
        for (double wait : {0.0, 0.1, 1.0, 4.0, 5.0, 12.0})
        {
            for (double window : {0.0, 0.5, 4.5, 30.0})
            {
                for (double draw : {0.0, 0.1, 0.5, 0.9, 1.0})
                {
                    auto d = SelectWorkerAlertOffset(window,
                                                     deadline,
                                                     0.1,
                                                     wait,
                                                     draw,
                                                     true,
                                                     true,
                                                     true);
                    assert(d.offset >= wait);
                    assert(d.spreadWindow <= window);
                    if (!d.deadlineInfeasible)
                    {
                        assert(d.offset + 0.1 <= deadline + 1e-12);
                    }
                    ++checks;
                }
            }
        }
    }
    bool invalid = false;
    try
    {
        SelectWorkerAlertOffset(1,
                                5,
                                0,
                                0,
                                std::numeric_limits<double>::quiet_NaN(),
                                true,
                                true,
                                true);
    }
    catch (const std::invalid_argument&)
    {
        invalid = true;
    }
    assert(invalid);
    // Endpoints recover the previous policies, while feasibility uses the full
    // legal wait even when the application submits before that wait expires.
    for (double wait : {0.0, 1.0, 7.0})
    {
        auto noWait = SelectWorkerAlertOffset(10, 5, 0.5, wait, 0.4, true, false, true);
        auto zero = SelectWorkerAlertOffset(10, 5, 0.5, wait, 0.4, true, true, true, 0);
        auto oldFull = SelectWorkerAlertOffset(10, 5, 0.5, wait, 0.4, true, true, true);
        auto one = SelectWorkerAlertOffset(10, 5, 0.5, wait, 0.4, true, true, true, 1);
        assert(zero.offset == noWait.offset && one.offset == oldFull.offset);
        assert(zero.deadlineInfeasible == (wait + 0.5 > 5));
    }
    for (double weight : {-0.1, 1.1, std::numeric_limits<double>::quiet_NaN()})
    {
        bool rejected = false;
        try { SelectWorkerAlertOffset(10, 5, 0.5, 1, 0.5, true, true, true, weight); }
        catch (const std::invalid_argument&) { rejected = true; }
        assert(rejected);
    }
    std::cout << "PASS: component switches, infeasible deadlines, invalid input, " << checks
              << " scheduling boundary combinations\n";
}
