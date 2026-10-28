---
name: missing-entry
description: Declares a script path that does not exist in the folder.
capabilities: [uia.read]
entry: scripts/absent.py
---

The declared `entry` is absent, so this skill could only fail at run time. The loader refuses it at
scan time instead.
