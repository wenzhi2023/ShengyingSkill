---
name: shengying
description: 使用声影账号查询授权模型、素材与作品，管理我的空间中的长期云端文件和项目目录，上传和下载媒体，设计音色、复用我的音色，调用声音合成、图片生成与编辑、H3 视频、数字人口播，查询或恢复已有任务。供用户直接使用或由其他创作技能调用。
metadata:
  version: "1.7.0"
---

# 声影

使用本目录的 Python 3.10+ 脚本 `scripts/shengying.py`。其他技能也可按 [命令与参数](references/api.md) 调用同一脚本，按 JSON 返回值处理。保留调用方提供的素材、提示词、模式和输出位置，不自动追加创作、剪辑或部署步骤。

1. 直接运行脚本，按顺序使用非空环境变量 `SHENGYING_API_KEY`、`~/.config/shengying/config.json`、旧版 `~/.config/shengying-h3/config.json` 的凭据。配置文件只读 `api_key`，仅文件缺失时查下一处。缺少时指导用户在声影 Cline「账号设置 → 智能体 API Key」创建并安全配置。禁止展示凭据或把密钥写入聊天、命令参数、日志、项目和发布包。先用 `whoami` 核对授权。只读 Key 仅允许 whoami、assets、tasks、inspect。创作需要对应模型已部署并授权。
2. 查询历史用 tasks 或 inspect。实际生成前查 assets 复用同模块素材，必要时 upload。只检查需要的模型，例如 `models --module video`。仅在需要全量检查时使用 `models`，避免唤醒无关服务。用户只要求方案、估算或查询时不要提交生成。
3. 生成时用 uuid 创建一次请求号，按参数表将 JSON 经标准输入传给 reserve。返回的 id 是云端任务编号。核对返回 payload 与本次请求一致后，只有明确需要新生成且状态 reserved 才执行 submit。不得本地缓存业务数据。
4. 中断或超时后用原编号 status 查询，必要时从 tasks 找回。预留响应丢失可用相同 request_id 和完全相同的参数恢复预留。不得换号重试。每 10–15 秒查询，completed 后用 download 保存至未占用的目标。failed、expired、deleted 停止，uncertain 或持续网络异常只查询原任务，报告编号及待确认状态。
5. 仅在可信环境运行。认证与记录走声影，媒体、推理和状态直连 Modal，服务可见运行环境的网络出口。创作 Key 可取得授权模型的服务密钥，撤销平台 Key 不会撤销已获取的服务密钥。勿展示配置、签名链接或请求头。

6. 音色设计默认选择 vox（VoxCPM2），用户指定 Qwen 时用 qwen。不要未经同意换模型。设计音色长期保留，用户主动删除后不可恢复。用 voices 查找可用音色，仅用于声音复刻：传 voice_task_id，并将样音台词作为 reference_text。视频多模态参考只使用上传的音频素材。确认来源模型与目标模型都在授权范围。用户要求保存自己的音色时，用 upload-voice 上传 3–30 秒 WAV/MP3 并填写名称和样音原文；音频直传 Modal，记录经声影保存，需创作 Key 和对应模块授权。

7. 管理「我的空间」用 drive，已知多个目录时优先一次执行 `drive ls / /角色 /场景`，按返回的 directories 顺序读取。单目录仍返回 path 和 items。需独立授权云盘的创作 Key 和 Python 依赖。首次使用请在运行 Skill 的环境安装 `python3 -m pip install modal==1.6.4 Pillow==12.2.0 av==16.1.0`。仅限可信设备，授权可获得整个 Modal 工作区凭据。默认不覆盖文件，删除和覆盖需要用户明确指示。先读取项目进度再接手，结束时写入用户指定的云端路径。仅同步用户选定的文件，不上传密钥、凭据文件或本地配置。临时素材与普通生成结果保留 7 天，音色与「我的文件」长期保留。

### 直接引用「我的文件」

创作需使用长期素材时，先用 `drive ls /角色` 确认路径，执行 `python3 scripts/shengying.py drive use "/角色/小雨.png" --module video --kind image`。只把返回的 `id` 填入创作参数的 `image_id` 或 `image_ids` 等素材字段，不填路径、file_id 或签名 URL。无需下载再上传。一次选多份素材时按顺序分别引用。只有用户要求创作时才进入 reserve 和 submit，重试预留时复用原素材 ID、完整参数及 request_id。

模块与类型支持 voice/audio、image/image、video/image|audio|video、shuziren/audio|video。需要模型权限、云盘授权和支持 import_drive 的同工作区部署。原件长期保存，模型内生成的临时素材可复用 7 天，过期后重新引用。引用不会生成作品。若部署过旧，提示升级，不自动改走本地下载。
