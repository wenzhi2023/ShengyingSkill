# 声影 Skill · Shengying

通过智能体调用声影的图片、语音、视频和数字人口播服务。与声影桌面端、网页端共用账号、素材和作品记录。可独立使用，也可供其他创作技能调用。

[下载最新版 ZIP](https://github.com/wenzhi2023/ShengyingSkill/releases/latest/download/shengying-skill.zip) · [声影官网下载页](https://modalweb.y8h.top/download/) · [命令与参数](references/api.md)

## 安装

需要 Python 3.10 或更高版本，仅使用标准库。下载 Releases 中的 `shengying-skill.zip`，解压后将整个 `shengying` 目录放入智能体的技能目录，重新加载技能。使用 Codex 也可以直接克隆：

```sh
git clone https://github.com/wenzhi2023/ShengyingSkill.git ~/.agents/skills/shengying
```

通过 Git 安装的用户可用 `git -C ~/.agents/skills/shengying pull --ff-only` 更新。版本号与声影 Cline 同步。

## 首次使用

1. 在声影 Cline 的「账号设置 → 智能体 API Key」创建密钥并选择模型。查看云端记录可用只读权限，生成需要创作权限及已部署的模型。
2. 在智能体运行环境中安全设置 `SHENGYING_API_KEY`。无需提供声影密码或 Modal 账号令牌。不要把密钥放入聊天、脚本、GitHub Issue 或命令行参数。
3. 试着说「用声影查看我的素材和最近的作品」。也可以在本目录执行 `python3 scripts/shengying.py whoami` 检查授权。

## 调用与费用

支持文生图、参考图编辑、声音合成、数字人口播，以及 H3 文生视频、图生视频、首尾帧和多模态参考。H3 提供经济、极速和画质增强三档，具体能力取决于部署版本。

生成可能产生 GPU 费用。使用同一个请求号预留任务，提交后保留云端任务编号。遇到超时先通过 status 查询原任务，避免重复生成。

认证和记录由声影处理。媒体和推理请求从运行环境直连 Modal，服务可见该环境的网络出口。创作权限允许取得授权模型的服务密钥，撤销平台密钥不会使已经取得的服务密钥失效。请仅在可信环境中使用。
