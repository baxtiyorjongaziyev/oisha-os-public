def test_regression():
    import json
    import os
    import shutil
    import subprocess
    from pathlib import Path

    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable")
    version = subprocess.check_output([node, "-p", "process.versions.node"], text=True, timeout=5)
    if tuple(map(int, version.split(".")[:2])) < (22, 13):
        pytest.skip("requires Node.js 22.13 or later")
    payload = {"source": Path("salescoach-ai/apps/api/src/negotiations/conversation-analysis.types.ts").read_text(encoding="utf-8"),
               "name": "clientIntent", "args": [" Hot "], "typed": True}
    program = r"""const vm = require("node:vm");
const {stripTypeScriptTypes} = require("node:module");
let input = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", s => input += s);
process.stdin.on("end", () => {
  const {source, name, args, typed} = JSON.parse(input);
  const lines = source.split(/\r?\n/);
  const header = new RegExp("^(?:export[ \\t]+(?:default[ \\t]+)?)?function[ \\t]+" + name + "[ \\t]*\\(");
  const starts = lines.flatMap((line, i) => header.test(line) ? [i] : []);
  if (starts.length !== 1) throw Error("expected one function");
  const start = starts[0];
  const inline = /\{.*\}\s*;?\s*$/.test(lines[start]);
  const end = inline ? start : lines.findIndex((line,i) => i > start && /^\}\s*;?\s*$/.test(line));
  if (end < 0) throw Error("unsupported function syntax");
  let code = lines.slice(start, end+1).join("\n").replace(/^export\s+(default\s+)?/, "").replace(/;\s*$/, "");
  if (typed) code = stripTypeScriptTypes(code);
  const options = {timeout: 750, contextCodeGeneration: {strings: false, wasm: false}};
  const script = '"use strict"; const fn = (' + code + '\n); fn(...JSON.parse(argsJSON))';
  const context = Object.create(null);
  context.argsJSON = JSON.stringify(args);
  const result = vm.runInNewContext(script, context, options);
  const output = JSON.stringify(result, (k, v) => {
    if (typeof v === "number" && !Number.isFinite(v)) throw Error("nonfinite");
    if (["undefined", "function", "symbol"].includes(typeof v)) throw Error("invalid JSON");
    if (v && typeof v === "object" && !Array.isArray(v) &&
        Object.prototype.toString.call(v) !== "[object Object]") throw Error("invalid object");
    return v;
  });
  if (!output || output.length > 65536) throw Error("unsupported result");
  process.stdout.write(output);
});"""
    env = {"PATH": str(Path(node).parent)}
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    result = subprocess.run(
        [node, "--permission", "--no-warnings", "--max-old-space-size=96", "-e", program],
        input=json.dumps(payload).encode(), capture_output=True, check=True, timeout=6,
        env=env,
    )
    actual = json.loads(result.stdout)
    assert actual == "hot"
