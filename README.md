# 为知笔记离线 Markdown 导出

从本机为知笔记数据目录**离线**导出 Markdown，支持基于正文与输出元数据的**增量更新**。

适用于：

- **新版 Mac 客户端**（Electron，`~/Library/Application Support/WizNote`）：IndexedDB 元数据 + HTTP 缓存中的 HTML
- **旧版客户端**（`~/.wiznote/<邮箱>/data/`）：SQLite `index.db` + `notes/` ZIP 包
- **Windows**：新版数据通常在 `%APPDATA%\WizNote`（可在配置中指定 `electron_dir`）

## 环境

```bash
git clone <你的仓库地址>
cd wiznote-export
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## 使用前（重要）

1. **完全退出为知笔记**（避免 IndexedDB / 缓存被占用）。
2. 在客户端中先完成**全量同步**，并尽量打开需要导出的笔记（未缓存的协作笔记可能无法离线导出正文）。
3. 再运行导出脚本。

## 命令

```bash
# 导出到当前目录下的 wiznote-backup（增量模式）
python wiznote_export.py export -o ./wiznote-backup

# 强制全量重导
python wiznote_export.py export -o ./wiznote-backup --full

# 从旧知识库 frontmatter 回填分类，并按 GUID 显式覆盖（覆盖参数可重复）
python wiznote_export.py export -o ./wiznote-backup --category-source ./旧知识库 --category-override DOC_GUID=/11.我的写作/04.灵感搜集/02.世界观/脑洞

# 显式清理脚本确认已迁移的旧 Markdown（默认保留）
python wiznote_export.py export -o ./wiznote-backup --prune-orphans

# 调试日志
python wiznote_export.py -v export -o ./wiznote-backup

# 查看导出状态
python wiznote_export.py status -o ./wiznote-backup

# 生成配置文件
python wiznote_export.py init-config -o ./wiznote-export.config.json
python wiznote_export.py export --config ./wiznote-export.config.json
```

## 输出结构

```
wiznote-backup/
├── 某分类/
│   └── 某标题.md
├── .wiznote-export/
│   ├── state.db          # 增量状态
│   ├── last_run.json     # 上次运行摘要
│   └── missing_content.csv
```

每篇笔记含 YAML frontmatter（`wiz_doc_guid`、`wiz_data_md5` 等），便于后续比对增量。

## 增量原理

- 导出逻辑版本变更后会自动触发重导（指纹含 `EXPORT_LOGIC_VERSION`）
- 状态保存在 `output/.wiznote-export/state.db`
- 增量判断包含正文内容、标题、分类和影响输出的配置
- 再次执行 `export` 时，未变化且文件仍在则**跳过**
- 默认保留旧 Markdown；`--prune-orphans` 只清理脚本已确认迁移的旧副本，不扫描删除手工文件或未缓存的笔记

## 导出质量说明

- 文件名优先使用 IndexedDB / HTML 中的**真实标题**（自动跳过乱码标题）
- HTML 从缓存 JSON 转义中还原，**换行为真实换行**（非字面量 `\n`）
- 正文在 `</html>` 处截断，避免混入 HTTP 证书等二进制垃圾
- 目录路径综合 IndexedDB、LevelDB 与 HTTP Cache 中的 `category`；可用 `--category-source` 从旧知识库 frontmatter 回填空分类，并用重复的 `--category-override DOC_GUID=/分类/路径` 明确覆盖
- **代码块**：识别为知 `wiz-code-container` 内隐藏的 `textarea`，导出为 Markdown ` ``` ` 围栏
- **引用 / 表格 / 加粗**：通过标准 HTML 经 html2text 转换，尽量保留
- **图片**：复制到笔记同级的 `images/` 目录，Markdown 内使用相对路径引用（需本地缓存或旧版 ZIP 中含 `index_files/`）

## 为什么云端很多条、本地只能导出较少？

「全部离线」不等于本机已有全部 HTML。工具只读 IndexedDB 元数据 + HTTP Cache；云端条目数常含附件与未缓存正文。详见导出后 `.wiznote-export/last_run.json` 与 `missing_content.csv`。

## 限制

| 情况 | 说明 |
|------|------|
| 协作笔记 | 本地常无 HTML 缓存，会标记为 `missing_content` |
| 未打开过的笔记 | 可能仅有元数据，需先在客户端打开或同步 |
| 仅挂在账号根目录的笔记 | 元数据里 category 只有 `/邮箱/`，会落入 `未分类/` |
| 目录名乱码或层级缺失 | 只使用可确认的分类段；原始层级不可确认时，使用旧库元数据或按 GUID 显式覆盖，不按同名目录猜测 |
| 图片 | 保留 HTML 中的 URL；未单独下载图床资源 |

协作笔记批量导出可考虑 [wiz2obsidian](https://github.com/awaken233/wiz2obsidian)（需联网账号 API）。

## 测试

```bash
PYTHONPATH=. python -m unittest discover -s tests -v
```

单元测试覆盖数据源检测、元数据解析、HTML 转换、路径安全、图片本地化、分类回填、两轮增量更新与安全清理；仅使用合成数据与临时目录。

## 运行报告字段

`last_run.json` 除导出计数外，还包含：

- `indexeddb_truncated`：是否有超大 IndexedDB 文件被截断读取
- `indexeddb_files_skipped`：无法读取的 LevelDB 文件数
