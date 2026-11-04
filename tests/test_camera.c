/* The C client (alia/camera.h) against a fake server on a real SOCK_SEQPACKET socket. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE  /* memfd_create, for the fake server */
#endif
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>

#include "alia/camera.h"

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)

static void send_fd(int s, const void* m, size_t n, int fd) {
    struct iovec iov = {(void*)m, n};
    struct msghdr h;
    memset(&h, 0, sizeof h);
    h.msg_iov = &iov, h.msg_iovlen = 1;
    char ctl[CMSG_SPACE(sizeof(int))];
    if (fd >= 0) {
        h.msg_control = ctl, h.msg_controllen = sizeof ctl;
        struct cmsghdr* c = CMSG_FIRSTHDR(&h);
        c->cmsg_level = SOL_SOCKET, c->cmsg_type = SCM_RIGHTS, c->cmsg_len = CMSG_LEN(sizeof(int));
        memcpy(CMSG_DATA(c), &fd, sizeof fd);
    }
    if (sendmsg(s, &h, 0) != (ssize_t)n) perror("sendmsg");
}

static uint32_t recv_type(int s, uint32_t* arg) {
    uint32_t b[8] = {0};
    if (recv(s, b, sizeof b, MSG_DONTWAIT) <= 0) return 0;
    if (arg) *arg = b[1];
    return b[0];
}

int main(void) {
    char path[] = "/tmp/alia-camera-test.sock";
    unlink(path);
    int l = socket(AF_UNIX, SOCK_SEQPACKET, 0);
    struct sockaddr_un a = {AF_UNIX, {0}};
    strcpy(a.sun_path, path);
    CHECK(bind(l, (struct sockaddr*)&a, sizeof a) == 0 && listen(l, 1) == 0);

    alia_camera cam;
    CHECK(alia_camera_connect(&cam, path) == 0);
    int s = accept(l, NULL, NULL);
    uint32_t arg;
    CHECK(recv_type(s, &arg) == CAM_MSG_HELLO && arg == CAM_PROTO_VERSION);
    CHECK(alia_camera_open(&cam, 1280, 720, 1) == 0);
    CHECK(recv_type(s, &arg) == CAM_MSG_OPEN && arg == 1280);

    struct cam_hello sh = {CAM_MSG_SERVER_HELLO, 2};
    send_fd(s, &sh, sizeof sh, -1);
    struct cam_pending pend = {CAM_MSG_PENDING};
    send_fd(s, &pend, sizeof pend, -1);
    CHECK(alia_camera_poll(&cam) == 2 && cam.server_version == 2 && cam.pending);

    struct cam_mode m;
    memset(&m, 0, sizeof m);
    m.type = CAM_MSG_MODE, m.width = 1640, m.height = 1232, m.stride = 1664, m.nbuf = 3, m.fps = 30;
    memcpy(m.order, "BGGR", 4);
    m.fx = 1357.1f;
    send_fd(s, &m, sizeof m, -1);
    for (uint32_t i = 0; i < 3; i++) {
        struct cam_buffer b = {CAM_MSG_BUFFER, i, 4096};
        int fd = memfd_create("buf", MFD_CLOEXEC);
        send_fd(s, &b, sizeof b, fd);
        close(fd);
    }
    static struct cam_params p;
    p.type = CAM_MSG_PARAMS, p.id = 5, p.tone[1023] = 1.0f, p.ccm[0] = 2.0f;
    send_fd(s, &p, sizeof p, -1);
    for (uint32_t i = 0; i < 3; i++) {
        struct cam_frame f;
        memset(&f, 0, sizeof f);
        f.type = CAM_MSG_FRAME, f.index = i, f.sequence = 10 + i, f.params = 5, f.exposure_us = 1000;
        send_fd(s, &f, sizeof f, -1);
    }
    CHECK(alia_camera_poll(&cam) == 8);
    CHECK(cam.mode_generation == 1 && cam.mode.width == 1640 && !cam.pending && cam.mode.fx > 1357.0f);
    CHECK(cam.buffer_fd[0] >= 0 && cam.buffer_fd[2] >= 0 && cam.buffer_fd[3] == -1);
    const alia_camera_frame* f = alia_camera_next(&cam);
    CHECK(f && f->index == 2 && f->sequence == 12);
    const struct cam_params* fp = alia_camera_params_of(&cam, f);
    CHECK(fp && fp->ccm[0] == 2.0f && fp->tone[1023] == 1.0f);
    /* the two skipped frames went back */
    uint32_t r1 = 99, r2 = 99;
    CHECK(recv_type(s, &r1) == CAM_MSG_RELEASE && recv_type(s, &r2) == CAM_MSG_RELEASE && r1 == 0 && r2 == 1);
    CHECK(alia_camera_next(&cam) == NULL);
    CHECK(alia_camera_release(&cam, 2) == 0 && recv_type(s, &arg) == CAM_MSG_RELEASE && arg == 2);
    CHECK(alia_camera_release(&cam, 2) == 0 && recv_type(s, NULL) == 0);  /* twice: nothing sent */

    /* a photo: paused, new mode (buffers dropped), resumed, the JPEG */
    CHECK(alia_camera_photo(&cam, 7) == 0 && recv_type(s, &arg) == CAM_MSG_PHOTO && arg == 7);
    struct cam_paused pz = {CAM_MSG_PAUSED, CAM_PAUSE_PHOTO};
    send_fd(s, &pz, sizeof pz, -1);
    CHECK(alia_camera_poll(&cam) == 1 && cam.paused);
    send_fd(s, &m, sizeof m, -1);
    struct cam_resumed rs = {CAM_MSG_RESUMED};
    send_fd(s, &rs, sizeof rs, -1);
    int jpeg = memfd_create("jpeg", MFD_CLOEXEC);
    CHECK(write(jpeg, "\xff\xd8\xff", 3) == 3);
    struct cam_photo_done d = {CAM_MSG_PHOTO_DONE, 7, 3};
    send_fd(s, &d, sizeof d, jpeg);
    close(jpeg);
    struct cam_error pe = {CAM_MSG_ERROR, CAM_ERR_BUSY, 8, "a photo is already being taken"};
    send_fd(s, &pe, sizeof pe, -1);
    CHECK(alia_camera_poll(&cam) == 4);
    CHECK(!cam.paused && cam.mode_generation == 2 && cam.buffer_fd[0] == -1);
    CHECK(cam.photo.request == 7 && cam.photo.size == 3 && cam.photo.fd >= 0);
    unsigned char got[3] = {0};
    CHECK(pread(cam.photo.fd, got, 3, 0) == 3 && got[0] == 0xff && got[1] == 0xd8);
    CHECK(cam.error.code == CAM_ERR_BUSY && cam.error.request == 8);

    /* fatal */
    struct cam_error fe = {CAM_MSG_ERROR, CAM_ERR_REVOKED, 0, "the permission was turned off"};
    send_fd(s, &fe, sizeof fe, -1);
    CHECK(alia_camera_poll(&cam) == -EPROTO && cam.error.code == CAM_ERR_REVOKED);
    close(s);
    CHECK(alia_camera_poll(&cam) == -EPIPE);
    alia_camera_close(&cam);
    close(l);
    unlink(path);
    printf("%s (%d failures)\n", failures ? "FAILED" : "ok", failures);
    return failures != 0;
}
