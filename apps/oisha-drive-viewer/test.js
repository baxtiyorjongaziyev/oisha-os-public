const assert = require("node:assert/strict");
const Viewer = require("./script.js");
const id = "test___file-123456789";
const link = "https://drive.google.com/file/d/" + id + "/view";
for (const suffix of ["", "?usp=sharing", "#page=2"]) assert.equal(Viewer.idFrom(link + suffix), id);
for (const url of [link.replace("https:", "http:"), link.replace(".com", ".com.example"), link + "/../bad", "javascript:void(0)", link.replace(id, "a/b")]) assert.equal(Viewer.idFrom(url), null);
assert.equal(typeof new Viewer().callbacks.destroy,"function");
