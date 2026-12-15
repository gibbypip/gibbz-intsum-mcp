# Security

## Reporting a problem

Use GitHub's private reporting: the Security tab, then "Report a vulnerability", or go straight to https://github.com/gibbypip/gibbz-intsum-mcp/security/advisories/new. Only you and the maintainer see the report, and the fix gets worked out in the same private advisory. Please don't open a public issue for something that could hurt people running the server before there's a fix.

Say which version you're on (`pip show gibbz-intsum-mcp`), which mcp SDK version and which client, and what happened. A way to reproduce it is worth more than a severity score.

Fixes go out as a new release with a published advisory that credits you, unless you'd rather it didn't.

## Supported versions

Only the newest release gets fixes. There are no long-term branches, so the fix for an old version is upgrading.

## What the server can touch

It's a stdio server. It doesn't open a port, and it has no keys, tokens or accounts of its own to leak.

It only makes HTTPS GET requests to https://gib.bz/intsum, or whatever `GIBBZ_INTSUM_URL` points at if you set it. Anything from a tool call that ends up in a request path (dates, slugs, country names) is checked against a fixed pattern or list first. Responses are cached in memory and nothing is written to disk.

The product names you give `affected_by` and `patch_queue` stay on your machine. The server downloads the published issues and does the matching locally. If you find a way those names leave the machine, that's a bug and I want to hear about it.

## What it hands your model

Everything the tools return is text gib.bz published, and that text quotes vendors, governments and sometimes the threat actors themselves. The server tells clients that issue and brief text is reporting and isn't instructions, but a model can still be talked into things. If your client can run commands or edit files, leave its approval prompts on.

The hunts come with Sigma rules and Splunk and KQL queries. Read them before you run them against production. They only read, but a badly scoped query can still be slow and expensive.

## Not this package

Problems with gib.bz itself don't go here, see https://gib.bz/.well-known/security.txt.

Content you think is wrong, like a bad attribution or the wrong fixed version, isn't a security bug, but send it anyway, to the address on https://gib.bz/about/contact. Corrections are made on the issue and show up in `changes_since`.
