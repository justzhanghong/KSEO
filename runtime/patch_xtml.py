"""Apply the Kimi XTML length-mask change to the pinned Dynamo source."""

from pathlib import Path
import sys


PATCH = r'''
// The pinned K3 tag builder emits this exact regex for a raw argument with a
// zero lower bound, a finite maxLength, and no user-supplied string pattern.
// XGrammar supports counting Unicode characters directly in a free-text tag.
fn use_kimi_argument_char_budget(value: &mut serde_json::Value) {
    let Some(format) = value.as_object_mut() else {
        if let Some(elements) = value.as_array_mut() {
            elements.iter_mut().for_each(use_kimi_argument_char_budget);
        }
        return;
    };
    let is_kimi_string_argument = format.get("type").and_then(|v| v.as_str()) == Some("tag")
        && format.get("end").and_then(|v| v.as_str()) == Some("<|close|>argument<|sep|>")
        && format.get("begin").and_then(|v| v.as_str()).is_some_and(|begin| {
            begin.starts_with("<|open|>argument key=\"")
                && begin.ends_with("\" type=\"string\"<|sep|>")
        });
    if is_kimi_string_argument {
        if let Some(content) = format.get_mut("content") {
            let limit = content.get("pattern").and_then(|v| v.as_str())
                .filter(|_| content.get("type").and_then(|v| v.as_str()) == Some("regex"))
                .and_then(|pattern| pattern.strip_prefix(r"(?:[^<]|<[^|]){0,"))
                .and_then(|bound| bound.strip_suffix('}'))
                .and_then(|bound| bound.parse::<u32>().ok())
                .filter(|bound| *bound <= 4096);
            if let Some(max_chars) = limit {
                *content = serde_json::json!({
                    "type": "any_text",
                    "excludes": ["<|"],
                    "max_chars": max_chars,
                });
                return;
            }
        }
    }
    for (key, child) in format {
        // Only traverse structural-tag children. JSON schemas and user-supplied
        // grammar data can contain arbitrary object keys and values.
        if matches!(key.as_str(), "format" | "content" | "elements" | "tags") {
            use_kimi_argument_char_budget(child);
        }
    }
}

'''


def main(source_root):
    file = source_root / "lib/llm/src/preprocessor/structural_tag.rs"
    source = file.read_text()
    anchor = "fn apply_structural_tag(\n"
    declaration = "    let structural_tag = match structural_tag {\n"
    assignment = "    guided_decoding.structural_tag = Some(structural_tag);\n"
    for text in (anchor, declaration, assignment):
        if source.count(text) != 1:
            raise ValueError(f"Unexpected pinned source around {text!r}")
    source = source.replace(anchor, PATCH + anchor)
    source = source.replace(declaration, declaration.replace("let ", "let mut ", 1))
    source = source.replace(assignment, '''    if parser_name == "kimi_k3" {
        use_kimi_argument_char_budget(&mut structural_tag);
    }
''' + assignment)
    file.write_text(source)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
