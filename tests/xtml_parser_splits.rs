use dynamo_parsers_v2::unified::{
    UnifiedEvent, UnifiedParserInit, UnifiedParserOutput, UnifiedParserStartingState,
    create_unified_parser_for_family,
};

const THINK: &str = "<|close|>think<|sep|>";
const RESPONSE: &str = "<|open|>response<|sep|>";
const CLOSE: &str = "<|close|>response<|sep|>";
const EOS: &str = "<|close|>message<|sep|><|end_of_msg|>";

fn main() {
    let terminal = format!("{THINK}{RESPONSE}visible \" and 世界{CLOSE}{EOS}");
    let orphan = "thought <|open|>argument key=\"x\" type=\"string\"<|sep|>hidden";
    let orphan_json = "thought <|open|>json type=\"object\"<|sep|>{\"x\":\"hidden";
    let example = format!("quoted \"{THINK}{RESPONSE}example{CLOSE}\" and ");
    let fixtures = [
        ("normal", format!("thought {terminal}"), "thought ".to_string(), "visible \" and 世界"),
        ("quoted handoff", format!("thought \"{terminal}"), "thought \"".to_string(), "visible \" and 世界"),
        ("orphan argument", format!("{orphan}{terminal}"), "thought ".to_string(), "visible \" and 世界"),
        ("orphan JSON", format!("{orphan_json}{terminal}"), "thought ".to_string(), "visible \" and 世界"),
        ("quoted example before answer", format!("{example}{terminal}"), example.clone(), "visible \" and 世界"),
        ("quoted example only", format!("{example}more{EOS}"), format!("{example}more"), ""),
    ];
    for (name, input, expected_thought, expected_visible) in fixtures {
        let mut checked = 0;
        for split in (0..=input.len()).filter(|split| input.is_char_boundary(*split)) {
            let mut parser = create_unified_parser_for_family("kimi_k3", &[]).unwrap();
            parser.initialize_request(UnifiedParserInit {
                starting_state: UnifiedParserStartingState::Reasoning,
                ..UnifiedParserInit::default()
            }).unwrap();
            let mut output = UnifiedParserOutput::default();
            parser.parse_into(&input[..split], &mut output).unwrap();
            parser.parse_into(&input[split..], &mut output).unwrap();
            let mut events = output.assembled();
            events.extend(parser.finish().unwrap().assembled());
            let (mut thought, mut visible) = (String::new(), String::new());
            for event in events {
                match event {
                    UnifiedEvent::Reasoning { text } => thought.push_str(&text),
                    UnifiedEvent::Text { text } => visible.push_str(&text),
                    UnifiedEvent::ToolCall { .. } => panic!("Unexpected tool call in {name}"),
                    _ => {}
                }
            }
            assert_eq!(thought, expected_thought, "{name}, split {split}");
            assert_eq!(visible, expected_visible, "{name}, split {split}");
            checked += 1;
        }
        println!("{name}: {checked} splits passed");
    }
}
