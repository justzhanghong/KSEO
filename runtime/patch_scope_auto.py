"""Keep the existing XTML fix and enable Dynamo's auto tool scope for Kimi."""

from pathlib import Path
import sys

import patch_xtml


def main(root):
    patch_xtml.main(root)
    path = root / "lib/llm/src/preprocessor/structural_tag.rs"
    source = path.read_text()
    anchor = "    let scope = config.map_or_else(Default::default, |config| config.scope);"
    replacement = '''    let scope = if is_kimi_k3_parser(Some(parser_name)) {
        StructuralTagScope::Auto
    } else {
        config.map_or_else(Default::default, |config| config.scope)
    };'''
    if source.count(anchor) != 1:
        raise ValueError("Expected one native structural-tag scope decision")
    path.write_text(source.replace(anchor, replacement))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
