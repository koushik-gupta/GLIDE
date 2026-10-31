/**
 * @file SmoothingFilter.cpp
 * @brief 1€ Filter implementation for hand tracking jitter reduction.
 */

#include "utils/SmoothingFilter.hpp"

#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace gestureflow {
namespace utils {

namespace {
constexpr double PI = 3.14159265358979323846;
constexpr double MIN_SAMPLE_FREQUENCY = 1.0;
constexpr double MAX_SAMPLE_FREQUENCY = 240.0;

bool valid_positive(double value) {
    return std::isfinite(value) && value > 0.0;
}
} // namespace

OneEuroFilter::OneEuroFilter(double freq, double mincutoff, double beta, double dcutoff)
    : m_freq(freq), m_mincutoff(mincutoff), m_beta(beta), m_dcutoff(dcutoff)
{
    if (!valid_positive(freq) || !valid_positive(mincutoff)
        || !std::isfinite(beta) || beta < 0.0 || !valid_positive(dcutoff)) {
        throw std::invalid_argument("OneEuroFilter parameters must be finite; frequency/cutoffs > 0 and beta >= 0");
    }
}

double OneEuroFilter::alpha(double cutoff) const {
    if (!valid_positive(cutoff) || !valid_positive(m_freq)) {
        return 1.0;
    }
    const double tau = 1.0 / (2.0 * PI * cutoff);
    const double te = 1.0 / m_freq;
    return 1.0 / (1.0 + tau / te);
}

double OneEuroFilter::filter(double x, int64_t timestamp_ms) {
    // Invalid sensor values must not poison the filter's retained state.
    if (!std::isfinite(x)) {
        return m_first_run ? 0.0 : m_x_prev;
    }

    if (timestamp_ms > 0) {
        if (m_last_ts > 0) {
            const int64_t delta_ms = timestamp_ms - m_last_ts;
            if (delta_ms > 0) {
                const double dt = static_cast<double>(delta_ms) / 1000.0;
                if (valid_positive(dt)) {
                    m_freq = std::clamp(1.0 / dt,
                                       MIN_SAMPLE_FREQUENCY,
                                       MAX_SAMPLE_FREQUENCY);
                }
            }
        }
        // Reset baseline on out-of-order/duplicate timestamps to avoid a
        // permanently stale interval being used for the next sample.
        m_last_ts = timestamp_ms;
    } else {
        m_last_ts = 0;
    }

    if (m_first_run) {
        m_first_run = false;
        m_x_prev = x;
        m_dx_prev = 0.0;
        return x;
    }

    const double dx = (x - m_x_prev) * m_freq;
    const double edx = m_dx_prev + alpha(m_dcutoff) * (dx - m_dx_prev);
    const double cutoff = m_mincutoff + m_beta * std::fabs(edx);
    const double ex = m_x_prev + alpha(cutoff) * (x - m_x_prev);

    m_x_prev = ex;
    m_dx_prev = edx;
    return ex;
}

void OneEuroFilter::reset() {
    m_first_run = true;
    m_x_prev = 0.0;
    m_dx_prev = 0.0;
    m_last_ts = 0;
}

void OneEuroFilter::set_min_cutoff(double mincutoff) {
    if (valid_positive(mincutoff)) {
        m_mincutoff = mincutoff;
    }
}

void OneEuroFilter::set_beta(double beta) {
    if (std::isfinite(beta) && beta >= 0.0) {
        m_beta = beta;
    }
}

SmoothingFilter::SmoothingFilter(double freq, double mincutoff, double beta)
    : m_filter_x(freq, mincutoff, beta)
    , m_filter_y(freq, mincutoff, beta)
{}

void SmoothingFilter::filter(double raw_x, double raw_y,
                             double& smooth_x, double& smooth_y,
                             int64_t timestamp_ms)
{
    smooth_x = m_filter_x.filter(raw_x, timestamp_ms);
    smooth_y = m_filter_y.filter(raw_y, timestamp_ms);
}

void SmoothingFilter::reset() {
    m_filter_x.reset();
    m_filter_y.reset();
}

void SmoothingFilter::set_params(double mincutoff, double beta) {
    if (!valid_positive(mincutoff) || !std::isfinite(beta) || beta < 0.0) {
        return;
    }
    m_filter_x.set_min_cutoff(mincutoff);
    m_filter_x.set_beta(beta);
    m_filter_y.set_min_cutoff(mincutoff);
    m_filter_y.set_beta(beta);
}

} // namespace utils
} // namespace gestureflow
