---
name: bad-capability
description: Declares a TOOL name (uia.click) where a capability (uia.act) belongs.
capabilities: [uia.read, uia.click]
---

`uia.click` is a tool in the planner's default set; the capability it exercises is `uia.act`. A
declaration that names the tool would let the gate answer a question nobody asked, so the loader
refuses it.
