/**
 * @file test_smoothing_filter.cpp
 * @brief Unit tests for SmoothingFilter / OneEuroFilter.
 *
 * Build with: cmake --build build --target gestureflow_tests
 * Run  with:  ctest --test-dir build -V
 *
 * Using a lightweight single-header test framework (doctest).
 * TODO: Add doctest header to third_party/ and enable this.
 */

// #define DOCTEST_CONFIG_IMPLEMENT_WITH_MAIN
// #include "doctest.h"

#include "utils/SmoothingFilter.hpp"
#include <iostream>
#include <cassert>
#include <cmath>
#include <limits>
#include <stdexcept>

// ── Minimal manual test runner (no framework dependency) ─────────────────────

static int passed = 0;
static int failed = 0;

#define CHECK(expr, msg) \
    do { \
        if (expr) { std::cout << "  [PASS] " << msg << "\n"; ++passed; } \
        else       { std::cerr << "  [FAIL] " << msg << "\n"; ++failed; } \
    } while(0)

void test_one_euro_filter_static_signal() {
    std::cout << "\nTest: OneEuroFilter — static signal converges\n";
    gestureflow::utils::OneEuroFilter f(30.0, 1.0, 0.007);

    // Feed constant value; output should converge very close to input
    double val = 0.5;
    double out = val;
    for (int i = 0; i < 60; ++i) out = f.filter(val);

    CHECK(std::fabs(out - val) < 0.01, "Output converges to constant input");
}

void test_one_euro_filter_reset() {
    std::cout << "\nTest: OneEuroFilter — reset works\n";
    gestureflow::utils::OneEuroFilter f(30.0, 1.0, 0.007);

    for (int i = 0; i < 10; ++i) f.filter(1.0);
    f.reset();
    double after = f.filter(0.0);
    // After reset, first call should return the raw value
    CHECK(std::fabs(after - 0.0) < 1e-9, "After reset, output = raw input");
}

void test_2d_smoother_passthrough() {
    std::cout << "\nTest: SmoothingFilter 2D — converges for both axes\n";
    gestureflow::utils::SmoothingFilter sf(30.0, 1.0, 0.007);

    double sx = 0.0, sy = 0.0;
    for (int i = 0; i < 60; ++i) sf.filter(0.3, 0.7, sx, sy);

    CHECK(std::fabs(sx - 0.3) < 0.01, "X axis converges to 0.3");
    CHECK(std::fabs(sy - 0.7) < 0.01, "Y axis converges to 0.7");
}

void test_invalid_values_do_not_poison_filter() {
    std::cout << "\nTest: OneEuroFilter — invalid samples are ignored\n";
    gestureflow::utils::OneEuroFilter f(30.0, 1.0, 0.007);
    const double first = f.filter(0.25, 1000);
    const double invalid = f.filter(std::numeric_limits<double>::quiet_NaN(), 1033);
    const double next = f.filter(0.25, 1066);

    CHECK(std::isfinite(first), "First output is finite");
    CHECK(std::fabs(invalid - first) < 1e-9, "NaN sample returns previous stable output");
    CHECK(std::isfinite(next), "Filter remains finite after an invalid sample");
}

void test_invalid_constructor_parameters_are_rejected() {
    std::cout << "\nTest: OneEuroFilter — invalid parameters are rejected\n";
    bool threw = false;
    try {
        gestureflow::utils::OneEuroFilter invalid(0.0, 1.0, 0.007);
    } catch (const std::invalid_argument&) {
        threw = true;
    }
    CHECK(threw, "Zero sample frequency throws invalid_argument");
}

void test_duplicate_and_out_of_order_timestamps_stay_finite() {
    std::cout << "\nTest: OneEuroFilter — timestamp edge cases\n";
    gestureflow::utils::OneEuroFilter f(30.0, 1.0, 0.007);
    f.filter(0.0, 1000);
    const double duplicate = f.filter(0.2, 1000);
    const double older = f.filter(0.4, 900);
    const double later = f.filter(0.6, 1033);

    CHECK(std::isfinite(duplicate), "Duplicate timestamps do not divide by zero");
    CHECK(std::isfinite(older), "Out-of-order timestamps remain finite");
    CHECK(std::isfinite(later), "Filter recovers after timestamp discontinuity");
}

int main() {
    std::cout << "=== GestureFlow C++ Unit Tests ===\n";

    test_one_euro_filter_static_signal();
    test_one_euro_filter_reset();
    test_2d_smoother_passthrough();
    test_invalid_values_do_not_poison_filter();
    test_invalid_constructor_parameters_are_rejected();
    test_duplicate_and_out_of_order_timestamps_stay_finite();

    std::cout << "\n=== Results: " << passed << " passed, " << failed << " failed ===\n";
    return failed > 0 ? 1 : 0;
}
