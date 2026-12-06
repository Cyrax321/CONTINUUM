# Changelog fragments

One file per PR, named after the issue it addresses
(`changelog.d/<issue-number>.md`), containing a single bullet in the
style of recent `CHANGELOG.md` entries, for example:

```markdown
- **Short description of the change (#123).**
  One or two sentences on what changed and where.
```

Maintainers assemble fragments into `CHANGELOG.md` under `Unreleased`
at release time and delete the consumed fragment files. This file is
the convention note and is not a fragment.
