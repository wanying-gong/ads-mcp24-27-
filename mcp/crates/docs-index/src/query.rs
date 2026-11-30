//! Lexical normalization shared by retrieval and ranking, without invented API names.

/// Keep CamelCase boundaries before lowercasing; otherwise `openWorkspace` cannot
/// find `open_workspace`, and `TouchstoneReadOptions` loses its read/write intent.
pub(super) fn words(text: &str) -> Vec<String> {
    // RFPro is a product acronym, not the two concepts "RF" and "Pro".
    let text = text.replace("RFPro", "rfpro").replace("RFPRO", "rfpro");
    let chars: Vec<_> = text.chars().collect();
    let mut spaced = String::new();
    for (i, &ch) in chars.iter().enumerate() {
        if ch.is_uppercase()
            && i > 0
            && (chars[i - 1].is_lowercase()
                || (chars[i - 1].is_uppercase()
                    && chars.get(i + 1).is_some_and(|next| next.is_lowercase())
                    && !(i + 2 == chars.len() && chars[i + 1] == 's')))
        {
            spaced.push(' ');
        }
        spaced.extend(ch.to_lowercase());
    }
    // A small domain vocabulary translates intent, never a query to a specific
    // result. The result still has to exist in the selected installation's index.
    for (from, to) in [
        ("参数修改回调", "parameter changed callback"),
        ("刷新", "update"),
        ("更新", "update"),
        ("修改", "changed"),
        ("回调", "callback"),
        ("标注", "annotation"),
        ("摆放", "placement"),
        ("旋转", "rotate"),
        ("移动", "move"),
        ("视图", "view"),
        ("谐波平衡", "harmonic balance"),
        ("数据库", "database"),
        ("工作空间", "workspace"),
        ("工作区", "workspace"),
        ("原理图", "schematic"),
        ("数据集", "dataset"),
        ("数据文件", "data file"),
        ("文件", "file"),
        ("网表", "netlist"),
        ("设计库", "library"),
        ("元件库", "library"),
        ("实例", "instance"),
        ("元件", "instance"),
        ("电阻", "resistor"),
        ("设计", "design"),
        ("读取", "read"),
        ("读入", "read"),
        ("导入", "read"),
        ("导出", "write file"),
        ("打开", "open"),
        ("关闭", "close"),
        ("保存", "save"),
        ("创建", "create"),
        ("新建", "create"),
        ("添加", "add"),
        ("删除", "delete"),
        ("重命名", "rename"),
        ("生成", "generate"),
        ("仿真", "simulation"),
        ("参数", "parameter"),
        ("废弃", "deprecated"),
    ] {
        spaced = spaced.replace(from, &format!(" {to} "));
    }
    spaced
        .split(|ch: char| !ch.is_alphanumeric())
        .filter(|word| !word.is_empty())
        .map(|word| {
            match word {
                "apis" => "api",
                "cells" => "cell",
                "layers" => "layer",
                "methods" => "method",
                "members" => "member",
                "creating" => "create",
                "plotting" => "plot",
                "pcell" => "parameterized cell",
                "tech" => "technology",
                "parameters" | "param" => "parameter",
                "orient" | "orientation" | "rotated" | "rotating" => "rotate",
                "annotations" => "annotation",
                // RFPro uses the shared create/update_empro_view SDK entry points.
                "empro" => "rfpro",
                "reading" => "read",
                "writing" => "write",
                "simulations" | "simulator" | "sim" | "simulated" => "simulation",
                "simulate" | "simulating" => "run simulation",
                "app" => "application",
                "props" | "properties" | "attribute" | "attributes" => "property",
                "components" | "component" | "instances" => "instance",
                "datasets" => "dataset",
                "workspaces" => "workspace",
                "libraries" => "library",
                "import" => "read",
                "export" => "write file",
                _ => word,
            }
            .to_owned()
        })
        .flat_map(|word| {
            word.split_whitespace()
                .map(str::to_owned)
                .collect::<Vec<_>>()
        })
        .collect()
}

pub(super) fn normalized(text: &str) -> String {
    words(text).join(" ")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn engineering_intents_keep_their_operation() {
        assert_eq!(normalized("旋转元件"), "rotate instance");
        assert_eq!(normalized("刷新元件标注"), "update instance annotation");
        assert_eq!(normalized("参数修改回调"), "parameter changed callback");
        assert_eq!(normalized("create RFPro view"), normalized("创建RFPro视图"));
        assert_eq!(normalized("Instance.orient"), "instance rotate");
        assert_eq!(normalized("读取CSV文件"), "read csv file");
    }
}
