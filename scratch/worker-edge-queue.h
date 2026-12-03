#ifndef WORKER_EDGE_QUEUE_H
#define WORKER_EDGE_QUEUE_H

#include <algorithm>
#include <cstdint>
#include <limits>
#include <stdexcept>
#include <utility>

/** A single non-preemptive FIFO server, represented in integer nanoseconds. */
class WorkerEdgeQueue
{
  public:
    /** @param serviceNs Constant per-job service duration, in nanoseconds. */
    explicit WorkerEdgeQueue(int64_t serviceNs = 0)
        : m_service(serviceNs)
    {
        if (serviceNs < 0)
        {
            throw std::invalid_argument("Negative service duration");
        }
    }

    /**
     * Predict when a newly arriving job would start without reserving service.
     * @param arrivalNs Arrival time in nanoseconds.
     * @return Projected start time in nanoseconds.
     */
    int64_t ProjectedStart(int64_t arrivalNs) const
    {
        return std::max(arrivalNs, m_available);
    }

    /**
     * Reserve service for a job; arrivals must be supplied in chronological order.
     * @param arrivalNs Arrival time in nanoseconds.
     * @return Start and finish times in nanoseconds.
     */
    std::pair<int64_t, int64_t> Reserve(int64_t arrivalNs)
    {
        if (arrivalNs < m_lastArrival)
        {
            throw std::invalid_argument("Non-chronological or negative arrival");
        }
        const int64_t start = ProjectedStart(arrivalNs);
        if (m_service > std::numeric_limits<int64_t>::max() - start)
        {
            throw std::overflow_error("Edge service time overflow");
        }
        m_lastArrival = arrivalNs;
        m_available = start + m_service;
        return {start, m_available};
    }

  private:
    int64_t m_service;        //!< Constant service time.
    int64_t m_available{0};   //!< Next available service instant.
    int64_t m_lastArrival{0}; //!< Most recent accepted arrival.
};

#endif
