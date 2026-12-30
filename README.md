# 每日精选 RSS · daily-feeds

零噪音、高信噪比的个人三栏精选 RSS，托管于 GitHub Pages，适合直接在 iOS / macOS **NetNewsWire**、Reeder、Follow 等阅读器中订阅。

## 订阅地址

- 总页面（含一键复制与预览）：https://zhitao-zeng.github.io/daily-feeds/
- **《Kaggle 观察》**：https://zhitao-zeng.github.io/daily-feeds/feed-kaggle.xml
- **《RSI 实战专栏》**：https://zhitao-zeng.github.io/daily-feeds/feed-rsi.xml
- **《AI 副业与实战访谈》**：https://zhitao-zeng.github.io/daily-feeds/feed-sidehustle.xml
- 三栏合并总订阅：https://zhitao-zeng.github.io/daily-feeds/feed.xml
- OPML 2.0 一键导入：https://zhitao-zeng.github.io/daily-feeds/subscriptions.opml

## 原则

1. **仅使用公开来源**：不接入任何私有数据、账号排名或需要绕过登录/反爬的站点。
2. **宁缺毋滥**：评分门槛 ≥ 80/100，每栏每日最多 5 条；无够格新条目则当日留空。
3. **发布前隐私校验**：自动扫描 `docs/` 下全部产物，发现敏感模式即中止发布。
4. **轻量无膨胀**：核心管道仅依赖 Python 3 标准库 + `curl`。

## 本地测试

```bash
python3 -m unittest discover -s tests -v
```
