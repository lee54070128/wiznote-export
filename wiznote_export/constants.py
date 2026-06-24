"""共享常量，避免魔术数字散落各处。"""

# IndexedDB 元数据块扫描窗口（字节）；遇下一个 docGuid 会提前截断
INDEXEDDB_CHUNK_WINDOW = 8192

# UTF-16 category 路径在 chunk 内向前搜索范围
CATEGORY_UTF16_SEARCH_BYTES = 512

# 单文件 IndexedDB 读取上限（按文件解析，避免全局拼接截断）
MAX_INDEXEDDB_FILE_BYTES = 128 * 1024 * 1024

# 增量指纹：导出逻辑版本（清洗/修复变更时递增以触发重导）
EXPORT_LOGIC_VERSION = 7

# 正文二进制检测采样长度
BINARY_SAMPLE_CHARS = 8000

# HTML 缓存 JSON 转义检测窗口
HTML_ESCAPE_PROBE_CHARS = 800

# 图片：单文件最大读取量、单张图片最大写入量
MAX_CACHE_FILE_READ_BYTES = 100 * 1024 * 1024
MAX_IMAGE_WRITE_BYTES = 20 * 1024 * 1024

# 状态数据库权限（仅 Unix 生效）
STATE_DB_MODE = 0o600
OUTPUT_DIR_MODE = 0o755

# 单条缓存文件扫描上限（parse_cache_html）；超大文件另读尾部
MAX_CACHE_SCAN_BYTES = 50 * 1024 * 1024
CACHE_TAIL_READ_BYTES = 8 * 1024 * 1024
