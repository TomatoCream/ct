// Log-linear latency histogram (HdrHistogram-style), ns units, 1 ns .. ~137 s (larger values land in the top bucket).
//
// Values below 128 get one bucket each; above, every power of two is split
// into 64 equal buckets, so a bucket is at most 1/64 of its low edge wide.
// Reported values are bucket midpoints: relative error <= 1/128 (0.78 %).
// Fixed size, no allocation after construction; reset = memset.
#pragma once
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>

namespace ct::ring {

class Hist {
 public:
  static constexpr int kSubBits = 6;                 // 64 buckets per octave
  static constexpr int kSub = 1 << kSubBits;
  static constexpr int kMaxShift = 30;               // top octave: 64 << 30 ns (~69 s) .. 128 << 30 ns
  static constexpr int kBuckets = (kMaxShift + 2) * kSub;
  static constexpr uint64_t kMaxValue = (uint64_t(2 * kSub) << kMaxShift) - 1;

  static int index(uint64_t v) {
    if (v < uint64_t(2 * kSub)) return int(v);
    if (v > kMaxValue) v = kMaxValue;
    const int msb = 63 - __builtin_clzll(v);
    const int shift = msb - kSubBits;
    return (shift + 1) * kSub + int((v >> shift) - kSub);
  }
  static uint64_t low(int i) {
    if (i < 2 * kSub) return uint64_t(i);
    const int shift = i / kSub - 1;
    return uint64_t(i % kSub + kSub) << shift;
  }
  static uint64_t high(int i) {
    if (i < 2 * kSub) return uint64_t(i);
    const int shift = i / kSub - 1;
    return low(i) + (uint64_t(1) << shift) - 1;
  }

  void record(uint64_t v) {
    ++c_[index(v)];
    ++n_;
    sum_ += v;
    if (v < min_) min_ = v;
    if (v > max_) max_ = v;
  }
  void reset() {
    std::memset(c_, 0, sizeof c_);
    n_ = 0;
    sum_ = 0;
    min_ = ~0ull;
    max_ = 0;
  }
  void add(const Hist& o) {
    for (int i = 0; i < kBuckets; ++i) c_[i] += o.c_[i];
    n_ += o.n_;
    sum_ += o.sum_;
    if (o.min_ < min_) min_ = o.min_;
    if (o.max_ > max_) max_ = o.max_;
  }

  uint64_t count() const { return n_; }
  uint64_t min() const { return n_ ? min_ : 0; }
  uint64_t max() const { return max_; }
  double mean() const { return n_ ? double(sum_) / double(n_) : 0.0; }
  uint64_t bucket(int i) const { return c_[i]; }

  // q in [0, 1]; midpoint of the bucket holding the ceil(q * n)-th value, clamped to [min, max].
  double quantile(double q) const {
    if (!n_) return 0.0;
    uint64_t rank = uint64_t(q * double(n_) + 0.999999);
    if (rank < 1) rank = 1;
    if (rank > n_) rank = n_;
    uint64_t acc = 0;
    for (int i = 0; i < kBuckets; ++i) {
      acc += c_[i];
      if (acc >= rank) {
        double mid = 0.5 * double(low(i) + high(i));
        if (mid < double(min_)) mid = double(min_);
        if (mid > double(max_)) mid = double(max_);
        return mid;
      }
    }
    return double(max_);
  }

  // CSV buckets "low_ns,high_ns,count" (non-empty buckets only).
  bool write_csv(const std::string& path) const {
    FILE* f = std::fopen(path.c_str(), "w");
    if (!f) return false;
    std::fputs("low_ns,high_ns,count\n", f);
    for (int i = 0; i < kBuckets; ++i)
      if (c_[i]) std::fprintf(f, "%llu,%llu,%llu\n", (unsigned long long)low(i), (unsigned long long)high(i), (unsigned long long)c_[i]);
    std::fclose(f);
    return true;
  }

 private:
  uint64_t c_[kBuckets] = {};
  uint64_t n_ = 0, sum_ = 0, min_ = ~0ull, max_ = 0;
};

} // namespace ct::ring
