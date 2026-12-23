use std::fmt::Write;
fn main() {
    let modules = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../Modules");
    let mut files: Vec<_> = std::fs::read_dir(&modules)
        .expect("Modules/")
        .map(|e| e.unwrap().path().join("actions.yaml"))
        .filter(|p| p.is_file())
        .collect();
    files.sort();
    let mut out = String::from("pub const CATALOG: &[(&str, &str)] = &[\n");
    for f in &files {
        let f = f.canonicalize().unwrap();
        println!("cargo:rerun-if-changed={}", f.display());
        writeln!(out, "({0:?}, include_str!({0:?})),", f.display().to_string()).unwrap();
    }
    out.push_str("];\n");
    std::fs::write(std::path::Path::new(&std::env::var("OUT_DIR").unwrap()).join("catalog.rs"), out).unwrap();
    slint_build::compile_with_config(
        "ui/app.slint",
        slint_build::CompilerConfiguration::new().with_style("fluent".into()),
    )
    .unwrap();
}
