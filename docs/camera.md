# 相机（卡带用）

掌机后面的摄像头（IMX219，800 万像素）。卡带拿到的是**原始的 8 位拜耳帧**，在自己的着色器里去马赛克、调颜色、缩放，一遍就画出来；系统同时给出每一帧的白平衡和颜色参数，照着参考着色器做，画出来和系统相机一样。拍照由系统做（全分辨率、系统的 ISP），结果是 JPEG。

> 用 alia-engine 做游戏的话，引擎会把这些包成相机纹理和 `e.camera.photo()`，不用直接碰这里的接口。下面是给自己写渲染的原生 / Python 卡带看的。

## 1. 声明权限

```toml
[permissions]
camera = true
```

不声明就连不上相机。声明了的卡带打开相机时，如果用户还没定，系统会弹窗问（游戏这时被挂起，用户回答后自动继续）：允许、仅限这次（到游戏退出为止，下次再问）、不允许；用户以后在**设置 → 权限 → 相机**里能改成允许、每次询问或不允许。等待回答时你会先收到 PENDING。用户关掉权限时，正在用的相机立刻停（`REVOKED`）。只有在前台的卡带能用相机；卡带被挂起（Home 键、系统菜单）时相机暂停，回来时自动恢复。

## 2. 接口

- C / C++：`include/alia/camera.h`（单头文件，不带 GL、不开线程），协议定义在 `include/alia/camera_proto.h`
- Python：`alia.camera`
- 参考着色器：`camera/alia_camera.glsl`（GLSL ES 3.00）：`alia_camera_rgb()` 每个像素完整去马赛克；画得比模式尺寸的一半还小（比如从 1640 模式画 640×360 的贴图）时用 `alia_camera_rgb_cell()`，每个 2×2 单元一个颜色，省一半多的 GPU

```c
#include <alia/camera.h>

alia_camera cam;
alia_camera_connect(&cam, NULL);
alia_camera_open(&cam, 1280, 720, 1);        // 你画的尺寸；要不要全视野
// 每帧：
alia_camera_poll(&cam);                       // 读到达的消息，不阻塞（也可以 poll alia_camera_fd()）
if (cam.mode_generation != my_generation) {   // 新的模式：缓冲区是新的
    /* 丢掉旧的导入；把 cam.buffer_fd[0..cam.mode.nbuf) 各导入一次成 R8 纹理
       （EGL dmabuf，行距 cam.mode.stride；也可以 mmap） */
}
const alia_camera_frame* f = alia_camera_next(&cam);   // 最新一帧，旧的自动还回去
if (f) {
    const struct cam_params* p = alia_camera_params_of(&cam, f);   // 颜色参数
    /* 用 alia_camera.glsl 画 cam.buffer_fd[f->index]；GPU 用完（fence）后： */
    alia_camera_release(&cam, f->index);
}
```

- **系统挑模式**：你说想要的尺寸和视野，系统挑能满足的最小模式（640×480 @ 60、1640×1232 全视野 @ 30、1920×1080 中心裁切 @ 30），`cam.mode` 告诉你拿到的是哪个；缩放在你的着色器里做。
- **最多同时拿 2 帧**（画着的和最新的）；不还的话只是拿到的帧变少，相机不会等你。
- **颜色**：每帧带白平衡和色温；颜色矩阵、暗角表、色调曲线在 PARAMS 里，只在变化时发；帧里写着它用哪一份。参考着色器的输入和步骤在文件开头写着。不想管颜色的话只用白平衡也行，只是颜色不如系统相机准。
- **方向**：`cam.mode.turn` 是 0 或 90（顺时针，相对掌机横屏的上方），参考着色器的 `alia_camera_pixel()` 处理它。
- **内参**：`cam.mode` 里的 fx fy cx cy 和畸变系数（原始帧像素、转向之前）；`intrinsics_measured` 为 0 时是模组的典型值，不是这台机器标定的。
- **拍照**：`alia_camera_photo(&cam, 请求号)`；系统拍一张全分辨率的、视野和你现在的模式一样、已经转正的 JPEG，放在 memfd 里给你（`cam.photo`），你自己用存档接口存。**一张约 3–4 MB**：要留照片的卡带记得在清单里把 `[save] quota_kb` 调大（默认只有 1 MB），写满时存档接口会报 ENOSPC。拍照那一下预览会停半秒左右（`cam.paused`），之后会来新的模式和缓冲区。
- **错误**：`cam.error.code` 是 `CAM_ERR_*`：用户拒绝（DENIED）、权限被关（REVOKED）、别人在用（BUSY）、没有相机（UNAVAILABLE）、不在前台（SUSPENDED）……游戏可以按它显示自己的提示。`cam.pending` 为真时表示正在等用户回答。

协议的完整定义和保证（消息顺序、字段含义）见 `include/alia/camera_proto.h` 开头的注释。
