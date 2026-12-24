# 调用约定

从技能根目录执行 `python3 scripts/shengying.py 命令`，Windows 可用 `py -3`。成功返回 JSON，失败退出码非零。记录读写和云盘操作需要 modal==1.6.4 及具备创作和云盘权限的 Key。

每次启动按以下顺序读取凭据，遇到格式错误或权限错误即停止。

1. 非空环境变量 `SHENGYING_API_KEY`，适合给单个智能体指定独立授权。
2. `~/.config/shengying/config.json` 的 `api_key` 字段。
3. 新文件不存在时兼容 `~/.config/shengying-h3/config.json` 的同名字段。

只在可信设备上共享。macOS 和 Linux 的配置文件用 0600，目录建议 0700。更换共享 Key 时更新新文件的字段，下一次调用即生效。已设置环境变量的进程须更新或取消覆盖。先运行 `whoami` 核对授权，再撤销旧 Key。不要将本地配置打包或提交。

| 命令 | 用途 |
|---|---|
| whoami | 用户及 key.profile、key.modules、有效期 |
| models [--module video] | 只检查指定模块，省略时最多并发检查 3 个服务，可能唤醒服务 |
| assets / tasks | 从工作区 shengying-records 读取已授权部署的记录，数组键同命令名 |
| inspect --task UUID | 云端记录快照 |
| upload --module video --kind image --file 路径 | 上传并返回素材 id。kind 可为 image、audio、video |
| upload-voice --module vox --name 名称 --text 样音原文 --file 路径 | 上传音色到我的音色；音频直传 Modal，记录保存到 Modal Dict |
| download-asset --asset UUID --out 路径 | 保存原始素材 |
| uuid | 离线生成 request_id |
| reserve | 从 stdin 读一个 JSON 对象，在云端预留，返回 id、status、payload |
| submit --task UUID | 领取一次并提交，可能产生费用 |
| status --task UUID | 查询并同步进度，不提交推理 |
| download --task UUID --out 路径 | 刷新链接并保存成品，不覆盖文件 |

只读 JSON 查询在遇到短暂网络错误或 HTTP 408、502、503、504 时最多自动重试一次。上传、预留、领取、推理提交和状态写入不自动重试。领取或提交中断后按原任务编号查询。下载会检查非空和服务端声明的长度，失败时清理本次创建的文件，可按原编号重新下载。

## 预留示例

将 REQUEST_UUID 替换为 uuid 命令的输出字段，每次新任务只取一次。示例为传给 reserve 的标准输入。

```json
{"module":"video","request_id":"REQUEST_UUID","task_type":"text_to_video","prompt":"海面泛起微光","duration":5,"aspect_ratio":"16:9","generation_mode":"fast"}
```

所有任务都要 module 和 request_id。素材引用由客户端在提交前解析。可传 upload 或 assets 返回的业务 id，不能传模型 File ID。

- voice 传 text、audio_id、reference_text（参考录音原文）、speed（0.5–2）。支持下列音频来源。
- image 传 prompt、aspect_ratio（1:1、16:9、9:16）、seed（0 至 4294967295 整数）。task_type 为 text_to_image 或 image_to_image。后者加 reference_ids（1–10 个不同的图片引用，按顺序）。图片 PNG/JPEG/WebP，最大 20 MiB。
- video 传 prompt、duration（5/10/15 秒）、aspect_ratio（16:9 或 9:16）、task_type。可选非负整数 seed 和 generation_mode（economy 经济、fast 默认极速、quality 画质增强）。画幅表示方向，勿传超分输出尺寸。text_to_video 无素材，image_to_video 加 image_id 或已完成图片作品的 image_task_id（需同时授权 image），first_last_frame 加 first_id 和 last_id，reference_to_video 加 image_ids、video_ids、audio_ids 数组（分别最多 9、3、3，总数 1–12）。
- shuziren 传 video_id、audio_id、resolution（720 或 1080）。素材为 MP4/MOV 与 WAV/MP3。

每个素材位置可使用以下来源。跨模型作品需要同时授权来源和目标模型。

- 云盘文件 `{"source":"drive","path":"/角色/小雨.png"}`，可加 `version` 固定到签名返回的版本。
- 历史作品 `{"source":"task","task_id":"作品 UUID"}`。
- 上传素材 `{"source":"asset","asset_id":"素材 UUID"}`。
- 外部公开资源 `{"source":"url","url":"https://example.com/a.png"}`。持久记录仅允许无账号、查询参数和片段的公开地址。模型 HTTPS 接口本身支持签名查询参数。

reserve 支持将 image、audio、video、first_frame、last_frame 写作单个来源，将 reference_images、reference_audios、reference_videos 写作数组。不要同时指定同义字段。

```json
{"module":"image","request_id":"替换为 UUID","task_type":"image_to_image","prompt":"换成雪景","aspect_ratio":"1:1","seed":42,"reference_images":[{"source":"drive","path":"/角色/小雨.png"}]}
```

输出通常分别为 WAV、PNG、MP4、MP4，以任务 metadata 为准。HTTP 401 检查密钥有效期，403 检查权限，429 检查并发及素材上限。提交后发生任何错误都保留原编号。

## 音色设计和我的音色

用 voices 查询我的音色（包含设计音色和上传音色）。设计不需要上传文件。按通用流程获取 request_id，预留并提交一次。例如

```json
{"request_id":"替换为 uuid 的返回值","module":"vox","name":"绘本老师","prompt":"温柔清亮的成年女声，语速适中，带着好奇和笑意。","text":"推开窗，小松鼠惊喜地发现，昨晚的种子已经开花了！"}
```

默认 vox，切换时用 qwen。name、prompt、text 必填，上限分别为 70、500、300 字符。VoxCPM2 自动识别语言，Qwen 可选 language 为 Auto、Chinese 或 English。新设计音色保留 7 天，旧音色按原有效期处理。普通作品、上传素材保留 7 天。
桌面端可在「创作记录」上传 3–30 秒的 WAV 或 MP3 样音，并填写名称和样音原文；新上传音色保留 7 天，同样通过 voice_task_id 复刻。
Skill 使用 `upload-voice` 执行同样操作，需要创作 Key 和对应 vox/qwen 模块授权。音频由客户端直传所选设计部署的 Modal，元数据经 SDK 写入 shengying-records；上传完成后用 voices 查询。
复用时须同时授权来源与目标模块。voice 用 voice_task_id 替代 audio_id，reference_text 取原任务 sample_text，核实与样音一致，录音限 3–30 秒。设计音色仅用于声音复刻；video 的多模态参考只使用上传的音频素材，不接受 voice_task_id。不要将链接写入参数。

音色记录在有效期内可恢复查询。voices 用原编号查询尚未确认的音色，返回 voices 及待确认编号 pending。记录查询需要创作及云盘权限。未领取的预留 7 天后过期。不要为确认旧结果创建新任务。

## 我的空间

在 Cline 账号设置中创建的新版 Key 默认拥有全部模型和云盘权限。使用旧 Key 时请确认具备创作和云盘权限。使用 Python 3.10+ 和 `python3 -m pip install modal==1.6.4 Pillow==12.2.0 av==16.1.0`。工作区令牌权限可能超出文件范围，撤销声影 Key 不会撤销已获取的 Modal 令牌。首次访问会创建 main 环境的 shengying-drive 卷。以下命令接在 scripts/shengying.py 后面。

- `drive ls /` 返回 path 和 items。已知多个路径时用 `drive ls / /EP01 /EP01/角色`，一次最多 16 个，按参数顺序返回 directories 数组。单次调用共享连接，最多并发读取 4 个目录，重复路径只读取一次。整批失败可分别查询。
- `drive mkdir /EP01` 创建目录。
- `drive upload 本地文件 /EP01/角色.png`、`drive download /EP01/角色.png 新文件.png`
- 上传图片、视频或转存成品时，本地从原件生成 JPEG 小图，和原文件一起写入同一 Volume。保留目录 `/.shengying-thumbnails-v1/` 由工具管理。已有文件不会自动下载补图。返回 warning 时原件已保存，不要重复上传或重新生成。音频不生成缩略图。
- `drive url /EP01/角色.png` 返回一小时有效的链接、文件名、大小和版本。不要将链接写入任务或日志。
- `--module voice` 支持 audio（WAV、MP3），image 支持 image（PNG、JPEG、WebP），shuziren 支持 audio（WAV、MP3）和 video（MP4、MOV），video 支持上述全部格式以及 M4A、FLAC、OGG 音频。仍需满足模型的大小和时长要求。
- `drive read /EP01/进度.md` 读取不超过 2 MB 的 UTF-8 文本。用 `drive write /EP01/进度.md` 从标准输入写入。
- `drive save-task 任务ID /EP01/成片.mp4`、`drive save-asset 素材ID /EP01/图.png`。单次转存上限 256 MB，超出时下载后上传。不会重新生成。
- upload 和 write 仅显式指定 --overwrite 时覆盖。多人操作时使用不同文件名，避免并发覆盖。`drive rm /EP01/旧图.png --confirm` 非递归删除，无法撤销。
