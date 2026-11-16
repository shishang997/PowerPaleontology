import os
from dataclasses import replace
from pathlib import Path

import pytest

from powerpaleontology_chunking import SemanticBlockChunker
from powerpaleontology_core import Chunk, ParsedDocument
from powerpaleontology_mineru_adapter.adapter import MinerUAdapterImpl
from powerpaleontology_mineru_adapter.client import MinerUClient, MinerUClientConfig


# 项目根目录：tests 的上一级目录。
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 默认使用 data/1.pdf；也可以通过 MINERU_TEST_PDF 指定其他 PDF。
DEFAULT_PDF_PATH = PROJECT_ROOT / "data" / "1.pdf"

# 只有显式设置 MINERU_ENABLE_REAL_TESTS=1 时才访问真实 MinerU API。
REAL_TESTS_ENABLED = os.getenv("MINERU_ENABLE_REAL_TESTS", "").strip().lower() in {
    "1", "true", "yes", "on"
}

pytestmark = pytest.mark.skipif(
    not REAL_TESTS_ENABLED,
    reason="Set MINERU_ENABLE_REAL_TESTS=1 to run the real PDF pipeline test",
)


def _load_env_file(path: Path) -> None:
    """读取简单的 KEY=VALUE 环境变量文件。

    项目里的 .env 使用了带引号的值，因此这里会同时去掉两侧空格和引号。
    """

    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        normalized_value = value.strip()

        # 兼容 MINERU_API_BASE = "https://mineru.net" 这种写法。
        if (
            len(normalized_value) >= 2
            and normalized_value[0] == normalized_value[-1]
            and normalized_value[0] in {'"', "'"}
        ):
            normalized_value = normalized_value[1:-1]

        # setdefault 可以让命令行或 CI 中已经设置的环境变量优先生效。
        os.environ.setdefault(key.strip(), normalized_value)


def _create_adapter() -> MinerUAdapterImpl:
    """创建用于真实 PDF 解析的 Adapter。

    集成测试等待时间比普通单元测试长，这里显式放大超时时间。
    """

    _load_env_file(PROJECT_ROOT / ".env")
    os.environ.setdefault("MINERU_TIMEOUT_SECONDS", "1800")

    client_config = MinerUClientConfig.from_env()
    client_config = replace(
        client_config,
        timeout_seconds=1800.0,
        poll_interval_seconds=2.0,
    )

    return MinerUAdapterImpl(client=MinerUClient(config=client_config))


def test_real_pdf_produces_blocks_and_chunks():
    """真实解析 PDF，并验证 Block -> Chunk 两条列表都可用。"""

    pdf_path = Path(os.getenv("MINERU_TEST_PDF", str(DEFAULT_PDF_PATH)))

    if not pdf_path.is_file():
        pytest.fail(f"Test PDF does not exist: {pdf_path}")

    # 第一步：MinerU Adapter 把本地 PDF 转成项目统一的 ParsedDocument。
    with _create_adapter() as adapter:
        document = adapter.parse_file(pdf_path)

    # ParsedDocument 自身承载解析出的 Block 列表。
    block_list = document.blocks

    # 解析结果必须包含可溯源的基本信息。
    assert isinstance(document, ParsedDocument)
    assert document.document_id
    assert document.source_path == str(pdf_path)
    assert block_list
    assert all(block.block_id for block in block_list)
    assert all(block.page_no > 0 for block in block_list)
    assert all(str(block.text or "").strip() for block in block_list)

    # 第二步：Chunking 模块把 Block 列表转换成检索用的 Chunk 列表。
    chunker = SemanticBlockChunker()
    chunk_list = chunker.chunk_document(document)

    # Chunk 是 Block 的上游检索单元，不能为空。
    assert chunk_list
    assert all(isinstance(chunk, Chunk) for chunk in chunk_list)

    # 建立 block_id -> Block 的索引，用于验证 Chunk 的溯源关系。
    block_ids = {block.block_id for block in block_list}

    for chunk in chunk_list:
        assert chunk.chunk_id
        assert chunk.document_id == document.document_id
        assert chunk.page_no > 0
        assert str(chunk.text or "").strip()
        assert chunk.block_ids
        assert set(chunk.block_ids).issubset(block_ids)
