# 电主轴热误差前沿论文 · 微信私人推送助手

定向监测 **数控机床 / 电主轴热误差建模、灰箱热网络（LPTRN/状态空间）、PINN（物理信息神经网络）、热滞后与变工况/跨工况预测** 方向的最新 SCI 论文，自动生成中文精读点评卡片并推送到个人微信（在微信里像看公众号文章一样直接点开阅读）。

---

## 3 分钟快速上手（本地运行）

### 第 1 步：获取免费微信推送 Token（PushPlus）
1. 电脑或手机打开 [https://www.pushplus.plus/](https://www.pushplus.plus/)
2. 微信扫码登录，按提示关注「**pushplus 推送加**」服务号。
3. 在「发送消息 → 一对一消息」页面复制你的 **`token`**。

### 第 2 步：填写配置文件 `.env`
1. 将当前目录下的 `.env.example` 复制一份，重命名为 **`.env`**。
2. 填入你的 `PUSHPLUS_TOKEN`。
3. （推荐）填入大模型 API Key（如 **DeepSeek** / **通义千问** / **智谱 GLM**），即可自动输出中文标题、星级推荐度、核心方法提炼与选题关联点评。
   - 不填 `LLM_API_KEY` 也能正常运行（会退化为关键词打分 + 英文摘要卡片）。

### 第 3 步：测试通道 & 一键推送
在当前目录打开终端（或直接双击 `.bat` 文件）：

```bash
# 1. 验证微信推送通道是否通畅（手机微信会立刻收到一条测试卡片）
python paper_pusher.py --test-push

# 2. 本地先预览排版效果（不推微信、不记历史），会自动生成 output/latest_preview.html
python paper_pusher.py --dry-run

# 3. 正式推送到微信（自动去重，推过的论文不会重复推）
python paper_pusher.py
```

也可以直接双击：
- `run_preview.bat`：本地抓取并在浏览器预览微信卡片效果
- `run_push.bat`：抓取并立刻推送到你的微信

---

## 进阶：上传到 GitHub 实现“电脑关机也能每周自动推送”（完全免费）

1. 在 GitHub 新建一个 **Private（私有）仓库**，把本 `paper_wechat_push` 文件夹里的所有文件上传上去（`.env` 已被 `.gitignore` 忽略，不会被上传）。
2. 打开仓库页面 → **Settings** → **Secrets and variables** → **Actions** → 点击 **New repository secret**，依次添加：
   - `PUSHPLUS_TOKEN`：你的 PushPlus Token（必填）
   - `LLM_API_KEY`：你的大模型 API Key（推荐）
   - `LLM_BASE_URL`：例如 `https://api.deepseek.com/v1`（用 DeepSeek 时可不填，默认就是它）
   - `LLM_MODEL`：例如 `deepseek-chat`（用 DeepSeek 时可不填）
3. 点开仓库顶部的 **Actions** → 选中 **Weekly Spindle Thermal Error Paper Push** → 点击 **Run workflow** 即可立刻在云端测试运行一次。
4. 以后每周一北京时间 **08:30**，GitHub 云端会自动扫描最新论文、AI 中文拆解、推送到你微信，并自动更新去重历史 `data/sent_history.json`。

---

## 如何微调追踪方向

直接编辑 `config.json`：
- `queries`：修改或新增 OpenAlex 布尔检索式
- `priority_journals`：增删重点关注的 SCI/中文核心期刊（命中的论文会高亮「重点期刊」徽章并加权）
- `boost_keywords`：调整你最关注的技术词权重（如 `physics-informed`、`thermal hysteresis`、`gray-box`）
- `lookback_days`：单次扫描的回溯天数（默认 `30` 天，配合历史去重既防漏刊又不重复）
