/**
 * @file SmoothingFilter.hpp
 * @brief Noise reduction filters for cursor movement and gesture coordinates.
 *
 * Implements multiple filtering strategies to reduce hand jitter.
 * The 1€ Filter is the gold standard for pointer tracking in HCI research.
 */

#pragma once

#include <cmath>
#include <cstdint>

namespace gestureflow {
namespace utils {

// ─────────────────────────────────────────────────────────────────────────────
// One Euro Filter (1€ Filter)
// The best low-latency jitter reduction filter for pointer tracking.
// See: https://cristal.univ-lille.fr/~casiez/1euro/
// ─────────────────────────────────────────────────────────────────────────────

/**
 * @class OneEuroFilter
 * @brief Implements the 1€ Filter for a single 1D signal.
 *
 * The 1€ Filter adapts its cutoff frequency based on the speed of the signal:
 * - Slow movement: Heavy smoothing (reduces jitter)
 * - Fast movement: Light smoothing (preserves responsiveness)
 */
class OneEuroFilter {
public:
    /**
     * @param freq  Sampling frequency in Hz (e.g., 30.0 for 30fps)
     * @param mincutoff Minimum cutoff frequency. Lower = smoother at rest.
     * @param beta  Speed coefficient. Higher = faster response when moving.
     * @param dcutoff Derivative cutoff (usually 1.0, rarely needs tuning)
     */
    explicit OneEuroFilter(
        double freq      = 30.0,
        double mincutoff = 1.0,
        double beta      = 0.007,
        double dcutoff   = 1.0
    );

    /**
     * @brief Filter a new raw value.
     * @param x The new raw input value.
     * @param timestamp_ms Timestamp of the sample. If 0, uses internal counter.
     * @return Filtered (smoothed) value.
     */
    double filter(double x, int64_t timestamp_ms = 0);

    /**
     * @brief Reset filter state.
     */
    void reset();

    // Tuning setters (can be changed at runtime via settings)
    void set_min_cutoff(double mincutoff) { m_mincutoff = mincutoff; }
    void set_beta(double beta)            { m_beta = beta; }

private:
    double alpha(double cutoff) const;

    double m_freq;
    double m_mincutoff;
    double m_beta;
    double m_dcutoff;

    double m_x_prev    = 0.0;
    double m_dx_prev   = 0.0;
    bool   m_first_run = true;
    int64_t m_last_ts  = 0;
};

// ─────────────────────────────────────────────────────────────────────────────
// 2D Cursor Smoother (wraps two OneEuroFilters for X and Y)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * @class SmoothingFilter
 * @brief Applies 1€ filtering independently to X and Y cursor coordinates.
 */
class SmoothingFilter {
public:
    explicit SmoothingFilter(
        double freq      = 30.0,
        double mincutoff = 1.0,
        double beta      = 0.007
    );

    /**
     * @brief Filter a 2D cursor position.
     * @param raw_x Raw X coordinate (normalized [0,1] or pixels)
     * @param raw_y Raw Y coordinate (normalized [0,1] or pixels)
     * @param[out] smooth_x Filtered X output
     * @param[out] smooth_y Filtered Y output
     */
    void filter(double raw_x, double raw_y,
                double& smooth_x, double& smooth_y,
                int64_t timestamp_ms = 0);

    void reset();

    /// Tune sensitivity at runtime
    void set_params(double mincutoff, double beta);

private:
    OneEuroFilter m_filter_x;
    OneEuroFilter m_filter_y;
};

} // namespace utils
} // namespace gestureflow
