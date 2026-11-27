#include "worker-edge-queue.h"

#include <cassert>
#include <iostream>

/** Verify FIFO waiting, zero service, idle gaps and invalid inputs without a simulator. */
int
main()
{
    WorkerEdgeQueue queue(50);
    assert(queue.Reserve(100) == std::make_pair(int64_t{100}, int64_t{150}));
    assert(queue.Reserve(120) == std::make_pair(int64_t{150}, int64_t{200}));
    assert(queue.Reserve(120) == std::make_pair(int64_t{200}, int64_t{250}));
    assert(queue.Reserve(300) == std::make_pair(int64_t{300}, int64_t{350}));
    WorkerEdgeQueue zero;
    assert(zero.Reserve(100) == std::make_pair(int64_t{100}, int64_t{100}));
    assert(zero.Reserve(100) == std::make_pair(int64_t{100}, int64_t{100}));
    bool invalid = false;
    try
    {
        queue.Reserve(299);
    }
    catch (const std::invalid_argument&)
    {
        invalid = true;
    }
    assert(invalid);
    bool overflow = false;
    try
    {
        queue.Reserve(std::numeric_limits<int64_t>::max());
    }
    catch (const std::overflow_error&)
    {
        overflow = true;
    }
    assert(overflow);
    std::cout
        << "PASS: FIFO reservations, ties, idle gap, zero service, invalid arrival and overflow\n";
}
