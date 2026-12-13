// One non-blocking pass of a uSockets event loop (epoll_wait with timeout 0).
// uSockets 0.8 only has us_loop_run (blocks forever); the uws writer must busy-spin
// like the other media, so it turns the loop itself (plan 004 §11.2).
#include <sys/epoll.h>

#include "internal/internal.h"
#include "libusockets.h"

// as in uSockets src/eventing/epoll_kqueue.c (epoll)
#define GET_READY_POLL(loop, index) (struct us_poll_t*)loop->ready_polls[index].data.ptr

void ct_us_loop_pump(struct us_loop_t* loop) {
  us_internal_loop_pre(loop);
  loop->num_ready_polls = epoll_wait(loop->fd, loop->ready_polls, 1024, 0);
  for (loop->current_ready_poll = 0; loop->current_ready_poll < loop->num_ready_polls; loop->current_ready_poll++) {
    struct us_poll_t* poll = GET_READY_POLL(loop, loop->current_ready_poll);
    if (poll) {
      int events = loop->ready_polls[loop->current_ready_poll].events;
      const int error = loop->ready_polls[loop->current_ready_poll].events & (EPOLLERR | EPOLLHUP);
      events &= us_poll_events(poll);
      if (events || error) us_internal_dispatch_ready_poll(poll, error, events);
    }
  }
  us_internal_loop_post(loop);
}
