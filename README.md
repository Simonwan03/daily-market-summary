# 每日全球宏观行情看板（GitHub Actions）

基于 **GitHub Actions** 定时自动抓取 **利率/通胀与信用利差（FRED）/ 全球核心汇率 / 大宗商品 / 全球核心股指（长桥实时行情）/ 加密与风险偏好** 五大宏观板块，无需服务器，自动完成：

1. 发送高兼容排版的 **HTML 邮件简报**（SMTP）。
2. 自动构建并发布 **GitHub Pages 静态网页**（含 7 日内联 SVG 迷你走势图、深浅色切换、历史日期归档）。
3. 将每日结构化 JSON 归档提交至 `data/`（既留档又避免 60 天无提交导致定时任务停用）。

---

## 美股收盘分析

默认开启 `report.enable_us_dashboard`，依赖 `heatmaps` 中的 SPY / QQQ 样本。热力图默认显示最近可用的 1D 收盘涨幅，支持 5D、1M、3M、YTD 和采集时快照。缺少成分股日线时回退到采集时快照。所有交互只读取构建时写入页面的数据，浏览器不会轮询行情接口。等面积模式便于比较涨跌分布。贡献模式用静态参考权重乘以区间涨跌幅，单位为百分点，仅作样本估算。

- 纽约时间 16:15 后才纳入当天日线。以 SPY 最后可用交易日为准，页面显示实际日期。采用 yfinance Close，未计入股息再投资。1M 和 3M 对应 21 和 63 个交易日。
- 广度按每个样本池独立统计，缺失行情不计入平盘，均线和 252 日新高低各自标明有效分母。异动榜合并两个样本池去重，比较前 20 个交易日的均量和最高收盘价。
- 行业矩阵展示 11 个行业 ETF，月超额为收益率之差。风格图展示 ETF 与 SPY 价格比率的变化。
- 日线缓存在 `.cache/us/`，按纽约收盘日期批量刷新两年历史。同一截止日只补取缺失或滞后的标的。GitHub Actions 通过缓存复用日线。抓取失败时优先使用可用的历史数据，缺少 SPY 基准时跳过收盘分析。
- 新快照保存到每日 JSON 的 `us_dashboard` 字段。旧报告保持原有内容，邮件模板不变。

## 快速上线步骤

### 1. 推送到 GitHub 仓库
建议创建 **Public（公开）仓库**（免费版 GitHub 仅公开仓库支持 GitHub Pages；邮箱与授权码存放在 Secrets 中，不会泄露）。

```bash
git init
git add .
git commit -m "init: daily global market summary"
git branch -M main
git remote add origin https://github.com/<你的用户名>/daily-market-summary.git
git push -u origin main
```

### 2. 开启 GitHub Pages
进入仓库的 **Settings -> Pages -> Build and deployment -> Source**，选择 **GitHub Actions**。

### 3. 配置 Secrets（长桥实时行情 + 邮件通知）
进入仓库的 **Settings -> Secrets and variables -> Actions -> New repository secret**，添加以下变量：

#### 长桥 OpenAPI 实时行情（A 股 / 港股 / 美股）
在 [Longbridge Developers](https://open.longbridge.com/) 开通开发者认证后获取（如暂未配置，系统会自动回退 `yfinance`）：

| Secret 名称 | 说明 | 备注 |
| :--- | :--- | :--- |
| `LONGBRIDGE_APP_KEY` | 长桥 OpenAPI App Key | 必填（启用长桥实时行情） |
| `LONGBRIDGE_APP_SECRET` | 长桥 OpenAPI App Secret | 必填（启用长桥实时行情） |
| `LONGBRIDGE_ACCESS_TOKEN` | 长桥 OpenAPI Access Token | 注意定期续期（默认有效期通常为 90 天） |

> 大宗商品期货/外汇/美债收益率继续使用 `yfinance`，加密货币继续使用 CoinGecko（自动兜底 `yfinance`）。如个别指数在长桥账号下无权限，也会自动回退 `yfinance`。

#### 邮件通知（SMTP）

| Secret 名称 | 说明 | 常见示例 |
| :--- | :--- | :--- |
| `SMTP_HOST` | SMTP 服务器地址 | QQ邮箱：`smtp.qq.com` / 163：`smtp.163.com` / Gmail：`smtp.gmail.com` |
| `SMTP_PORT` | SMTP 端口 | `465`（SSL，推荐）或 `587`（STARTTLS） |
| `SMTP_USER` | 发件人邮箱账号 | `123456@qq.com` |
| `SMTP_PASS` | 邮箱**授权码 / 应用专用密码**（非登录密码） | `abcdefghijklmnop` |
| `MAIL_TO` | 收件人邮箱（多人用英文逗号分隔） | `me@example.com,friend@example.com` |
| `SITE_URL` | （可选）自定义网页地址；不填默认自动拼接 GitHub Pages 地址 | `https://<用户名>.github.io/daily-market-summary` |

### 4. 手动触发首次验收
进入仓库 **Actions -> Daily Market Summary -> Run workflow**：
- 默认仅刷新并部署 GitHub Pages 网页（不发邮件、不提交 `data/`），适合随时手动生成行情快照。
- 需要测试发邮件或归档时，勾选 `send_email`（周末可同时勾选 `force_email`）或 `commit_archive`。

---

## 自定义配置（`config.yaml`）

所有关注标的与显示偏好都在 `config.yaml` 中维护：
- **增删自选股 / 指数**：编辑 `markets.<cn|hk|us|commodities|crypto>.items`。
- **切换涨跌颜色**：`report.color_scheme` 支持 `cn`（红涨绿跌）或 `us`（绿涨红跌）。
- **周末邮件开关**：`report.send_email_on_weekend` 默认 `false`（网页依然每日更新，仅邮件跳过周末）。
- **默认每天构建一次**，北京时间 07:33（UTC `33 23 * * *`）生成静态网页、提交归档并按邮件设置发送简报。计划触发可能延迟，页面显示实际快照时间和美股交易日期。
- **可选每小时快照**，在 `.github/workflows/daily_market_report.yml` 取消 `33 1-8,13-21 * * 1-5` 所在行的注释。UTC 工作日的北京时间 09:33–16:33、21:33–次日 05:33 每小时构建一次，只更新网页，不发邮件或提交归档。已有页面需重新加载才能看到新版本。

---

## 本地调试与测试

```bash
pip install -r requirements.txt

# （可选）配置长桥 OpenAPI 实时行情凭证；不配置则自动回退 yfinance
export LONGBRIDGE_APP_KEY="你的AppKey"
export LONGBRIDGE_APP_SECRET="你的AppSecret"
export LONGBRIDGE_ACCESS_TOKEN="你的AccessToken"

# 运行单元测试
pytest -v

# 拉取真实行情并在 dist/ 生成网页与邮件预览（不发送邮件）
python -m src.main --dry-run
```

运行完成后，直接用浏览器打开 `dist/index.html` 查看网页效果，打开 `dist/email_preview.html` 预览邮件排版。
