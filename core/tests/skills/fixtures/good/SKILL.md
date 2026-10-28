---
name: good
description: A well-formed fixture skill that writes one note into a folder beside its SKILL.md.
version: 1.0.0
trust: reviewed
capabilities: [uia.read, fs.write]
allowed_paths:
  - notes
entry: scripts/main.py
---

# Good skill

Write the text the user dictated into `notes/today.md`, then read it back so the write can be
verified. This body exists to prove progressive disclosure: the loader keeps the front matter and
reads *this* only when a run needs the instructions.
