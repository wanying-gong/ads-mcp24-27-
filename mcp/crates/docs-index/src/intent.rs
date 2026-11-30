//! Small lexical intent rules. Every result still comes from the selected corpus.
use crate::query;

const VERBS: &[&str] = &[
    "build",
    "open",
    "close",
    "create",
    "make",
    "add",
    "delete",
    "save",
    "generate",
    "read",
    "write",
    "run",
    "move",
    "rotate",
    "update",
    "set",
    "enable",
    "disable",
    "configure",
    "report",
];
const CARRIERS: &[&str] = &[
    "file",
    "api",
    "reference",
    "documentation",
    "help",
    "overview",
];
const INTRODUCTION: &[&str] = &[
    "a",
    "an",
    "the",
    "and",
    "or",
    "in",
    "on",
    "with",
    "to",
    "of",
    "how",
    "using",
    "use",
    "make",
    "create",
    "add",
    "run",
    "plot",
    "develop",
    "work",
    "python",
    "ads",
    "keysight",
    "guide",
    "example",
    "examples",
    "introduction",
    "overview",
    "documentation",
    "view",
    "data",
    "simulation",
];

pub(super) struct Topic {
    pub words: &'static [&'static str],
    pub expression: &'static str,
    pub recall: &'static [&'static str],
}
const TOPICS: &[Topic] = &[
    Topic { words: &["em", "simulation"],
        recall: &["rfpro", "empro"], expression: "\"rfpro\"* OR \"empro\"* OR \"em simulation\"*" },
    Topic { words: &["layer", "stack"],
        recall: &["substrate"], expression: "\"substrate\"* OR \"layer stack\"*" },
    Topic { words: &["s", "parameter"],
        recall: &["touchstone", "smatrixio", "sparameter"], expression: "\"touchstone\"* OR \"smatrixio\"* OR \"sparameter\"* OR \"s parameter\"* OR \"scattering\"*" },
    Topic { words: &["load", "pull"],
        recall: &["loadpull"], expression: "\"loadpull\"* OR \"load pull\"*" },
];

pub(super) struct Intent {
    pub literal: bool,
    pub private_names: bool,
    pub object: Vec<String>,
    pub state: bool,
    pub execution: bool,
    pub conceptual: bool,
    pub verbs: Vec<String>,
    pub subjects: Vec<String>,
    pub topics: Vec<&'static Topic>,
    primary: Vec<String>,
}

pub(super) fn facet(word: &str) -> bool {
    matches!(word, "property" | "method" | "member")
}

fn canonical(words: &[String]) -> Vec<String> {
    let mut out = Vec::new();
    let mut index = 0;
    while index < words.len() {
        let rest = &words[index..];
        let pair = rest.get(..2).map(|p| (p[0].as_str(), p[1].as_str()));
        let replacement = match pair {
            Some(("em", "simulation")) => Some("rfpro"),
            Some(("layer", "stack")) => Some("substrate"),
            Some(("parameterized", "cell")) => Some("pcell"),
            Some(("harmonic", "balance")) => Some("hb"),
            Some(("load", "pull")) => Some("loadpull"),
            _ => None,
        };
        if let Some(word) = replacement {
            out.push(word.to_owned());
            index += 2;
        } else {
            out.push(words[index].clone());
            index += 1;
        }
    }
    out
}

impl Intent {
    pub fn new(query: &str, tokens: &[String]) -> Self {
        let raw = query.to_lowercase();
        let raw: Vec<_> = raw.split(|ch: char| !ch.is_alphanumeric()).collect();
        let literal = !query.chars().any(char::is_whitespace) && query.contains(['.', '_']);
        let state = raw
            .iter()
            .any(|word| matches!(*word, "get" | "is" | "has" | "can"));
        let configuring = tokens
            .iter()
            .any(|word| matches!(word.as_str(), "set" | "enable" | "disable" | "configure"));
        let mut verbs: Vec<_> = tokens
            .iter()
            .filter(|word| VERBS.contains(&word.as_str()))
            .cloned()
            .collect();
        let execution = !literal
            && !state
            && !configuring
            && (verbs
                .iter()
                .any(|word| matches!(word.as_str(), "read" | "write" | "run"))
                || (verbs.iter().any(|word| word == "report")
                    && tokens
                        .iter()
                        .any(|word| matches!(word.as_str(), "csv" | "hdf5" | "mdf"))));
        if execution && verbs.iter().any(|word| word == "report") {
            verbs.retain(|word| word != "report");
            verbs.push("write".to_owned());
        }
        let conceptual = !literal && !state && verbs.is_empty();
        let private_names = query
            .split('.')
            .any(|segment| segment.starts_with('_') && !segment.starts_with("__"));
        let words = query::words(query);
        let object = if literal || state {
            Vec::new()
        } else {
            words
                .iter()
                .position(|word| VERBS.contains(&word.as_str()))
                .map(|index| {
                    words[index + 1..]
                        .iter()
                        .take_while(|word| {
                            !matches!(word.as_str(), "by" | "to" | "from" | "with" | "using")
                        })
                        .filter(|word| {
                            !matches!(
                                word.as_str(),
                                "a" | "an"
                                    | "the"
                                    | "new"
                                    | "file"
                                    | "data"
                                    | "result"
                                    | "results"
                                    | "output"
                                    | "input"
                                    | "view"
                            )
                        })
                        .cloned()
                        .collect()
                })
                .unwrap_or_default()
        };
        let primary = canonical(tokens)
            .into_iter()
            .filter(|word| !CARRIERS.contains(&word.as_str()))
            .collect();
        let subjects = tokens
            .iter()
            .filter(|word| {
                !VERBS.contains(&word.as_str())
                    && !matches!(
                        word.as_str(),
                        "keysight"
                            | "ads"
                            | "api"
                            | "de"
                            | "running"
                            | "valid"
                            | "available"
                            | "loaded"
                            | "connected"
                            | "closed"
                            | "enabled"
                    )
            })
            .cloned()
            .collect();
        let topics = TOPICS
            .iter()
            .filter(|topic| {
                tokens.windows(topic.words.len()).any(|window| {
                    window
                        .iter()
                        .map(String::as_str)
                        .eq(topic.words.iter().copied())
                })
            })
            .collect();
        Self {
            literal,
            private_names,
            object,
            state,
            execution,
            conceptual,
            verbs,
            subjects,
            topics,
            primary,
        }
    }

    pub fn operation_expression(&self) -> String {
        self.verbs
            .iter()
            .flat_map(|word| match word.as_str() {
                "write" => vec!["write", "writing", "export"],
                "read" => vec!["read", "reading", "import"],
                "run" => vec!["run", "running", "simulate", "simulating"],
                _ => vec![word.as_str()],
            })
            .map(|word| format!("\"{word}\"*"))
            .collect::<Vec<_>>()
            .join(" OR ")
    }

    /// A constructor or an overview can name the whole topic without repeating
    /// the user's generic words such as "file" or "reference". Modifiers remain:
    /// "simulation mode" is narrower than "simulation".
    pub fn primary_topic(&self, text: &str) -> bool {
        if self.literal || self.state || self.primary.is_empty() {
            return false;
        }
        let heading = text.split(['—', '–']).next().unwrap_or(text);
        let words = canonical(&query::words(heading));
        let words: Vec<_> = words
            .into_iter()
            .filter(|word| {
                self.primary.contains(word)
                    || (!INTRODUCTION.contains(&word.as_str())
                        && !CARRIERS.contains(&word.as_str()))
            })
            .collect();
        words == self.primary
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn intent(query: &str) -> Intent {
        Intent::new(query, &query::words(query))
    }
    #[test]
    fn an_overview_is_not_a_specialized_setting() {
        let value = intent("simulation");
        assert!(value.primary_topic("Create, Simulate, and Plot"));
        assert!(!value.primary_topic("Simulation Mode"));
        assert!(!value.primary_topic("Run a Memory Simulation"));
    }
    #[test]
    fn whole_concepts_keep_their_scope() {
        assert!(intent("layer stack").primary_topic("Substrate"));
        assert!(intent("Technology file").primary_topic("Tech"));
        assert!(intent("parameterized cell").primary_topic("make_pcell"));
        assert!(!intent("parameterized cell").primary_topic("update_pcell_parameters"));
    }
    #[test]
    fn explicit_properties_and_configuration_are_not_execution_requests() {
        assert!(!intent("example.Options.read_or_write").execution);
        assert!(!intent("enable csv report").execution);
        assert!(intent("report results to csv").execution);
    }
}
