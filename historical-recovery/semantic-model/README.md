# Historical semantic-model source — INACTIVE

This is an archival snapshot, not an active or deployable model. It contains
476 of 476 files in the specified source set: `definition.pbism` and the
475 `definition/**/*.tmdl` files. Every original filename has an additional
`.txt` suffix; relative paths and file contents are unchanged. Historical
semantics are not an endorsement of current configuration or authority.

The original source is available privately in the originating checkout at
`infra/terraform/fabric/semantic_models/aiops_semantic_model/`. Retrieve the
needed originals there through an authorized local access path. Do not remove
the suffixes in this archive or activate, deploy, or bind it without a separate
review and authorization.

## Clearance and scope

- Each complete source file was scanned offline with gitleaks 8.30.1, both as
  an explicitly named file and via standard input, with
  `--ignore-gitleaks-allow` and `--redact=100`. No findings or scan errors
  were reported. The default rules were used without a repository ignore file;
  built-in rule allowlists still apply.
- Context checks found GUIDs only in model `lineageTag` fields (473 files).
  Two files contain URLs: a public schema reference and a public service
  endpoint using workspace and lakehouse placeholders. Checks for email
  addresses, IPv4 addresses, Azure resource ID paths, credential assignment
  patterns, and potentially sensitive filenames did not identify files for
  withholding. These checks do not prove the absence of all sensitive data.
- No source files were withheld. The scope excludes `.platform`, live HTTP
  artifacts, screenshots, Terraform bindings, logs, state, and secret
  materials. None were needed to construct the archive.

## Integrity

`SHA256SUMS` records the SHA-256 digest of each archived source file and its
archive-relative path. All 476 copied files matched their source bytes when
archived. The manifest covers source copies, not this README. No independent
review or live validation is claimed.
