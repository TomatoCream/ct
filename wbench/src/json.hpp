// Minimal JSON value + writer (output only).
#pragma once
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <map>
#include <string>
#include <utility>
#include <variant>
#include <vector>

namespace wb {

class J {
 public:
  using Arr = std::vector<J>;
  using Obj = std::vector<std::pair<std::string, J>>;

  J() : v_(nullptr) {}
  J(std::nullptr_t) : v_(nullptr) {}
  J(bool b) : v_(b) {}
  J(int x) : v_(int64_t(x)) {}
  J(long x) : v_(int64_t(x)) {}
  J(long long x) : v_(int64_t(x)) {}
  J(unsigned x) : v_(uint64_t(x)) {}
  J(unsigned long x) : v_(uint64_t(x)) {}
  J(unsigned long long x) : v_(uint64_t(x)) {}
  J(double d) : v_(d) {}
  J(const char* s) : v_(std::string(s)) {}
  J(std::string s) : v_(std::move(s)) {}
  J(std::string_view s) : v_(std::string(s)) {}
  J(Arr a) : v_(std::move(a)) {}
  J(Obj o) : v_(std::move(o)) {}
  template <class V>
  J(const std::map<std::string, V>& m) : v_(Obj{}) {
    for (const auto& [k, x] : m) set(k, J(x));
  }

  static J obj() { return J(Obj{}); }
  static J arr() { return J(Arr{}); }

  J& set(const std::string& k, J x) {
    auto& o = std::get<Obj>(v_);
    for (auto& [kk, vv] : o)
      if (kk == k) {
        vv = std::move(x);
        return *this;
      }
    o.emplace_back(k, std::move(x));
    return *this;
  }
  J& push(J x) {
    std::get<Arr>(v_).push_back(std::move(x));
    return *this;
  }

  std::string dump() const {
    std::string s;
    write(s);
    return s;
  }

 private:
  std::variant<std::nullptr_t, bool, int64_t, uint64_t, double, std::string, Arr, Obj> v_;

  static void esc(std::string& out, const std::string& s) {
    out += '"';
    for (char c : s) {
      switch (c) {
        case '"': out += "\\\""; break;
        case '\\': out += "\\\\"; break;
        case '\n': out += "\\n"; break;
        case '\t': out += "\\t"; break;
        default:
          if (static_cast<unsigned char>(c) < 0x20) {
            char b[8];
            snprintf(b, sizeof b, "\\u%04x", c);
            out += b;
          } else {
            out += c;
          }
      }
    }
    out += '"';
  }

  void write(std::string& out) const {
    if (std::holds_alternative<std::nullptr_t>(v_)) out += "null";
    else if (auto* b = std::get_if<bool>(&v_)) out += *b ? "true" : "false";
    else if (auto* i = std::get_if<int64_t>(&v_)) out += std::to_string(*i);
    else if (auto* u = std::get_if<uint64_t>(&v_)) out += std::to_string(*u);
    else if (auto* d = std::get_if<double>(&v_)) {
      if (!std::isfinite(*d)) out += "null";
      else {
        char b[32];
        snprintf(b, sizeof b, "%.10g", *d);
        out += b;
      }
    } else if (auto* s = std::get_if<std::string>(&v_)) esc(out, *s);
    else if (auto* a = std::get_if<Arr>(&v_)) {
      out += '[';
      for (size_t k = 0; k < a->size(); ++k) {
        if (k) out += ',';
        (*a)[k].write(out);
      }
      out += ']';
    } else if (auto* o = std::get_if<Obj>(&v_)) {
      out += '{';
      for (size_t k = 0; k < o->size(); ++k) {
        if (k) out += ',';
        esc(out, (*o)[k].first);
        out += ':';
        (*o)[k].second.write(out);
      }
      out += '}';
    }
  }
};

} // namespace wb
