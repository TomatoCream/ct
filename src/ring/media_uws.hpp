// WebSocket medium over loopback TCP (plan 004 §11.2).
//
// Writer i: a uWebSockets server on ws_port_base + i, turned with non-blocking loop
// passes (busy-spin). ws_batch messages are corked into one write per reader;
// publish returns BackPressured while any reader has more than ws_max_backpressure
// bytes buffered (block policy: the slowest reader sets the pace).
// Reader: a minimal RFC 6455 client: blocking connect + handshake, then
// non-blocking recv and in-place frame parsing.
#pragma once
#ifdef CT_HAVE_UWS
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>
#include <x86intrin.h>

#include <algorithm>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

#include "App.h"
#include "media.hpp"
#include "msg.hpp"
#include "shm_ring.hpp" // PubResult
#include "timing.hpp"

extern "C" void ct_us_loop_pump(struct us_loop_t* loop);

namespace ct::ring {

struct UwsPub {
  struct PerSocket {};
  using WS = uWS::WebSocket<false, true, PerSocket>;

  std::unique_ptr<uWS::App> app;
  us_listen_socket_t* listen = nullptr;
  us_loop_t* loop = nullptr;
  std::vector<WS*> socks;
  size_t expected = 0, msg = 0, max_bp = 0;
  int batch = 1, pending = 0;
  uint64_t seq = 0;
  std::vector<uint8_t> stage;
  std::string err;

  std::string open(int port, size_t readers, size_t msg_size, const MediaParams& mp) {
    expected = readers;
    msg = msg_size;
    max_bp = mp.ws_max_backpressure;
    batch = std::max(1, mp.ws_batch);
    stage.assign(size_t(batch) * msg_size + 64, 0);
    app = std::make_unique<uWS::App>();
    uWS::App::WebSocketBehavior<PerSocket> b;
    b.compression = uWS::DISABLED;
    b.maxPayloadLength = 64 << 20;
    b.idleTimeout = 0;
    b.maxBackpressure = 0; // unlimited in uWS (it would drop); our window check runs before send
    b.closeOnBackpressureLimit = false;
    b.open = [this](WS* ws) { socks.push_back(ws); };
    b.close = [this](WS* ws, int, std::string_view) { socks.erase(std::remove(socks.begin(), socks.end(), ws), socks.end()); };
    app->ws<PerSocket>("/*", std::move(b));
    app->listen("127.0.0.1", port, [this](us_listen_socket_t* ls) { listen = ls; });
    if (!listen) return "uws: listen on 127.0.0.1:" + std::to_string(port) + " failed";
    loop = reinterpret_cast<us_loop_t*>(uWS::Loop::get());
    us_loop_integrate(loop);
    return {};
  }

  void pump() { ct_us_loop_pump(loop); }
  void idle() { pump(); }

  template <class F> PubResult publish(F&& fill, uint64_t& t_commit) {
    if (socks.size() < expected) {
      pump();
      return PubResult::NotConnected;
    }
    for (WS* ws : socks)
      if (ws->getBufferedAmount() > max_bp) {
        pump();
        return PubResult::BackPressured;
      }
    uint8_t* m = stage.data() + size_t(pending) * msg;
    fill(m);
    MsgHeader* h = reinterpret_cast<MsgHeader*>(m);
    h->seq = seq;
    t_commit = __rdtsc(); // = written into the cork buffer: corking delay lands in transit
    h->t_commit = t_commit;
    ++seq;
    if (++pending >= batch) flush();
    return PubResult::Ok;
  }

  void flush() {
    if (!pending) return;
    const int n = pending;
    for (WS* ws : socks)
      ws->cork([&] {
        for (int k = 0; k < n; ++k)
          ws->send(std::string_view(reinterpret_cast<const char*>(stage.data()) + size_t(k) * msg, msg), uWS::OpCode::BINARY);
      });
    pending = 0;
  }
  void tick(uint64_t) { pump(); }
  // after END: write out what is buffered, until the readers have it or the timeout
  void drain(uint64_t ticks) {
    const uint64_t t0 = __rdtsc();
    for (;;) {
      pump();
      bool empty = true;
      for (WS* ws : socks) empty = empty && ws->getBufferedAmount() == 0;
      if (empty || socks.empty() || __rdtsc() - t0 > ticks) break;
    }
    // let readers see END and close first, so their sockets don't linger in our buffers
    const uint64_t t1 = __rdtsc();
    while (!socks.empty() && __rdtsc() - t1 < ticks) pump();
    if (listen) us_listen_socket_close(0, listen);
    listen = nullptr;
  }
  std::string error() const { return err; }
};

struct UwsSub {
  int fd = -1;
  std::vector<uint8_t> buf;
  size_t rd = 0, wr = 0;
  bool closed = false;
  std::string err;

  std::string open(int port, size_t msg_size) {
    buf.assign(std::max<size_t>(size_t{4} << 20, 4 * (msg_size + 16)), 0);
    fd = ::socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return std::string("socket: ") + std::strerror(errno);
    int one = 1;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    sockaddr_in a{};
    a.sin_family = AF_INET;
    a.sin_port = htons(uint16_t(port));
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (::connect(fd, reinterpret_cast<sockaddr*>(&a), sizeof a) != 0)
      return "connect 127.0.0.1:" + std::to_string(port) + ": " + std::strerror(errno);
    const std::string req =
        "GET / HTTP/1.1\r\nHost: 127.0.0.1:" + std::to_string(port) +
        "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n";
    if (::send(fd, req.data(), req.size(), 0) != ssize_t(req.size())) return "handshake send failed";
    // read the 101 response (the server answers while it waits for START)
    const uint64_t t0 = mono_raw_ns();
    for (;;) {
      pollfd p{fd, POLLIN, 0};
      if (::poll(&p, 1, 100) > 0) {
        const ssize_t r = ::recv(fd, buf.data() + wr, buf.size() - wr, 0);
        if (r <= 0) return "handshake: connection closed";
        wr += size_t(r);
        const std::string_view s(reinterpret_cast<const char*>(buf.data()), wr);
        const size_t e = s.find("\r\n\r\n");
        if (e != std::string_view::npos) {
          if (s.find(" 101 ") == std::string_view::npos) return "handshake refused: " + std::string(s.substr(0, 80));
          rd = e + 4;
          break;
        }
      }
      if (mono_raw_ns() - t0 > 10000000000ull) return "handshake timeout";
    }
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
    return {};
  }

  uint64_t next() const { return 0; }

  template <class H> int poll(H&& handler, int limit) {
    int n = 0;
    for (;;) {
      while (n < limit) {
        const size_t avail = wr - rd;
        if (avail < 2) break;
        const uint8_t* f = buf.data() + rd;
        const int op = f[0] & 0x0f;
        size_t hdr = 2;
        uint64_t len = f[1] & 0x7f;
        if (len == 126) {
          if (avail < 4) break;
          len = (uint64_t(f[2]) << 8) | f[3];
          hdr = 4;
        } else if (len == 127) {
          if (avail < 10) break;
          len = 0;
          for (int k = 0; k < 8; ++k) len = (len << 8) | f[2 + k];
          hdr = 10;
        }
        if (f[1] & 0x80) hdr += 4; // masked (not from a server, but tolerate)
        if (avail < hdr + len) {
          if (hdr + len > buf.size()) {
            err = "frame larger than the receive buffer";
            closed = true;
          }
          break;
        }
        if (op == 0x2) {
          handler(f + hdr, size_t(len));
          ++n;
        } else if (op == 0x8) {
          closed = true;
        }
        rd += hdr + size_t(len);
      }
      if (n >= limit || closed) return n;
      // need more bytes
      if (rd == wr) rd = wr = 0;
      else if (rd > buf.size() / 2 || buf.size() - wr < 65536) {
        std::memmove(buf.data(), buf.data() + rd, wr - rd);
        wr -= rd;
        rd = 0;
      }
      const ssize_t r = ::recv(fd, buf.data() + wr, buf.size() - wr, 0);
      if (r > 0) {
        wr += size_t(r);
        continue;
      }
      if (r == 0) closed = true;
      return n;
    }
  }
  void tick(uint64_t) {}
  bool writer_alive(uint64_t, uint64_t) const { return !closed; }
  bool failed() const { return !err.empty(); }
  std::string error() const { return err; }
  void leave() {
    if (fd >= 0) ::close(fd);
    fd = -1;
  }
};

} // namespace ct::ring
#endif
