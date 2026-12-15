# Security

## Reporting a problem

Email gibby at gib dot bz. Encrypted is preferred, the key is at https://gib.bz/about/contact and the fingerprint is `9BC1 A08E 333A 0E33 DF04 8C13 A894 545D 2B8B 1870`. Please don't open a public issue for something that could hurt people running the server before there's a fix.

Say which version you're on (`pip show gibbz-intsum-mcp`), which mcp SDK version and which client, and what happened. A way to reproduce it is worth more than a severity score.

Fixes go out as a new release and the release notes credit you, unless you'd rather they didn't.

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

Problems with gib.bz itself go to the same address, see https://gib.bz/.well-known/security.txt.

Content you think is wrong, like a bad attribution or the wrong fixed version, isn't a security bug, but email it anyway. Corrections are made on the issue and show up in `changes_since`.
