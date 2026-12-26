"""Install the audited reference bundled with the Windows source distribution."""

import gzip
import hashlib
from pathlib import Path

from .storage import home

ROOT = Path(__file__).resolve().parent.parent
DIGEST = "96fc334229df78d34f92479f5cb22c3d8d4a6ec2aee54ddd7583edd6de0ef633"
SOURCE = ROOT / "models" / "controlled" / "aux34-dec18.json.xz"
if not SOURCE.is_file():
    SOURCE = SOURCE.with_suffix(".gz")
SIZE = 40619144


def install(root=None, source=None):
    source = source or SOURCE
    target = (root or home()) / "references" / "reply-controls-v1.json"
    if target.is_symlink() or target.exists():
        return "保留已有指纹库"
    if not source.is_file() or source.is_symlink():
        return "未提供预置库，仍可使用型号回执"
    opener = gzip.open
    if source.suffix == ".xz":
        import lzma

        opener = lzma.open
    with opener(source, "rb") as stream:
        contents = stream.read(SIZE + 1)
    if len(contents) != SIZE or hashlib.sha256(contents).hexdigest() != DIGEST:
        raise ValueError("预置指纹库未通过完整性校验")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("xb") as f:
            f.write(contents)
    except FileExistsError:
        return "保留已有指纹库"
    return "已导入 34 款文本模型的主评分和辅助评分，以及 96 个模型标识"


if __name__ == "__main__":
    print(install())
