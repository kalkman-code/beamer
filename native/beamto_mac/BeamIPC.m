#import "BeamIPC.h"
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stddef.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

static const NSUInteger MaxFrame = 1048576;

static double Now(void) {
    struct timespec value;
    clock_gettime(CLOCK_MONOTONIC, &value);
    return value.tv_sec + value.tv_nsec / 1000000000.0;
}

static BOOL Ready(int fd, short events, double deadline) {
    for (;;) {
        int remaining = (int)((deadline - Now()) * 1000);
        if (remaining <= 0) return NO;
        struct pollfd descriptor = {.fd = fd, .events = events};
        int result = poll(&descriptor, 1, remaining);
        if (result < 0 && errno == EINTR) continue;
        return result > 0 && (descriptor.revents & events) != 0;
    }
}

static NSDictionary *Failure(NSError **error, NSString *description) {
    if (error) *error = [NSError errorWithDomain:@"uk.co.kalkman.beamer.finder" code:1
                                      userInfo:@{NSLocalizedDescriptionKey: description}];
    return nil;
}

NSDictionary *BeamRequest(NSString *socketPath, NSDictionary *payload, NSError **error) {
    NSData *json = [NSJSONSerialization dataWithJSONObject:payload options:0 error:error];
    if (!json || json.length + 1 > MaxFrame) return Failure(error, @"The selection is too large.");
    NSMutableData *frame = [json mutableCopy];
    [frame appendBytes:"\n" length:1];
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    const char *path = socketPath.fileSystemRepresentation;
    if (strlen(path) >= sizeof(address.sun_path)) return Failure(error, @"Beamer's socket path is too long.");
    strlcpy(address.sun_path, path, sizeof(address.sun_path));
    address.sun_len = (unsigned char)(offsetof(struct sockaddr_un, sun_path) + strlen(path) + 1);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return Failure(error, @"Could not connect to Beamer.");
    fcntl(fd, F_SETFL, O_NONBLOCK);
    int noSignal = 1;
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noSignal, sizeof(noSignal));
    double deadline = Now() + 3.0;
    BOOL connected = connect(fd, (struct sockaddr *)&address, address.sun_len) == 0;
    if (!connected && errno == EINPROGRESS && Ready(fd, POLLOUT, deadline)) {
        int result = 0;
        socklen_t length = sizeof(result);
        connected = getsockopt(fd, SOL_SOCKET, SO_ERROR, &result, &length) == 0 && result == 0;
    }
    uid_t uid;
    gid_t gid;
    if (!connected || getpeereid(fd, &uid, &gid) != 0 || uid != getuid()) {
        close(fd);
        return Failure(error, @"Beamer is not running. Open Beamer, then try again.");
    }
    NSUInteger sent = 0;
    while (sent < frame.length && Ready(fd, POLLOUT, deadline)) {
        ssize_t count = send(fd, (const char *)frame.bytes + sent, frame.length - sent, 0);
        if (count < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (count <= 0) break;
        sent += (NSUInteger)count;
    }
    NSMutableData *response = [NSMutableData data];
    BOOL complete = NO;
    while (sent == frame.length && response.length < MaxFrame && Ready(fd, POLLIN, deadline)) {
        char buffer[8192];
        ssize_t count = recv(fd, buffer, MIN(sizeof(buffer), MaxFrame - response.length), 0);
        if (count < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (count <= 0) break;
        [response appendBytes:buffer length:(NSUInteger)count];
        const char *newline = memchr(response.bytes, '\n', response.length);
        if (newline) {
            complete = (NSUInteger)(newline - (const char *)response.bytes) == response.length - 1;
            break;
        }
    }
    close(fd);
    if (!complete) return Failure(error, @"Beamer did not reply. Check its Transfers page before trying again.");
    id reply = [NSJSONSerialization JSONObjectWithData:response options:0 error:error];
    if (![reply isKindOfClass:[NSDictionary class]] ||
        CFGetTypeID((__bridge CFTypeRef)(reply[@"ok"] ?: [NSNull null])) != CFBooleanGetTypeID()) {
        return Failure(error, @"Beamer returned an invalid response.");
    }
    if (![reply[@"ok"] boolValue]) {
        NSString *message = reply[@"error"];
        if (![message isKindOfClass:[NSString class]] || message.length > 1024 || !message.length)
            message = @"Beamer could not prepare these files. Check its Transfers page.";
        return Failure(error, message);
    }
    return reply;
}
