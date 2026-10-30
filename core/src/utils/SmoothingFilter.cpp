/**
 * @file SmoothingFilter.cpp
 * @brief 1€ Filter implementation for hand tracking jitter reduction.
 *
 * Reference:
 *   Géry Casiez, Nicolas Roussel, Daniel Vogel (2012)
 *   "1€ Filter: A Simple Speed-based Low-pass Filter for Noisy Input in Interactive Systems"
 *   CHI 2012, https://doi.org/10.1145/2207676.2208639
 */

#define _USE_MATH_DEFINES
#include "utils/SmoothingFilter.hpp"
#include <chrono>
#include <cmath>

namespace gestureflow {
namespace utils {

// ─────────────────────────────────────────────────────────────────────────────
// OneEuroFilter
// ─────────────────────────────────────────────────────────────────────────────

OneEuroFilter::OneEuroFilter(double freq, double mincutoff, double beta, double dcutoff)
    : m_freq(freq), m_mincutoff(mincutoff), m_beta(beta), m_dcutoff(dcutoff)
{}

double OneEuroFilter::alpha(double cutoff) const {
    double tau = 1.0 / (2.0 * M_PI * cutoff);
    double te  = 1.0 / m_freq;
    return 1.0 / (1.0 + tau / te);
}

double OneEuroFilter::filter(double x, int64_t timestamp_ms) {
    // Update frequency estimate if timestamp provided
    if (timestamp_ms > 0 && m_last_ts > 0) {
        double dt = (timestamp_ms - m_last_ts) / 1000.0; // seconds
        if (dt > 0.0) m_freq = 1.0 / dt;
    }
    m_last_ts = timestamp_ms;

    if (m_first_run) {
        m_first_run = false;
        m_x_prev    = x;
        m_dx_prev   = 0.0;
        return x;
    }

    // Derivative (speed) estimate
    double dx   = (x - m_x_prev) * m_freq;
    double edx  = m_dx_prev + alpha(m_dcutoff) * (dx - m_dx_prev);

    // Adaptive cutoff frequency
    double cutoff = m_mincutoff + m_beta * std::fabs(edx);

    // Filtered value
    double ex = m_x_prev + alpha(cutoff) * (x - m_x_prev);

    m_x_prev  = ex;
    m_dx_prev = edx;

    return ex;
}

void OneEuroFilter::reset() {
    m_first_run = true;
    m_x_prev    = 0.0;
    m_dx_prev   = 0.0;
    m_last_ts   = 0;
}

// ─────────────────────────────────────────────────────────────────────────────
// SmoothingFilter (2D wrapper)
// ─────────────────────────────────────────────────────────────────────────────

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
    m_filter_x.set_min_cutoff(mincutoff);
    m_filter_x.set_beta(beta);
    m_filter_y.set_min_cutoff(mincutoff);
    m_filter_y.set_beta(beta);
}

} // namespace utils
} // namespace gestureflow
