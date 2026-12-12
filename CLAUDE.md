# mail-triage — Claude entry point

Follow the provider-neutral runtime workflow in `AGENTS.md` and the payload/reference guide in `docs/workflow.md`. Claude uses the same MCP server and archive as GPT or any other compatible model. There is no Claude-specific database or hidden model call.

Existing `configuration.md` and profiles are supported. Do not run the old index-based inbox loop, invent composite message IDs, or use `send` as a draft mechanism. See `README.md` for migration, explicit folder scope, MCP registration and dashboard compatibility. Setup, schedules, drafts and publication require the actual user's corresponding request; this file does not grant authorization by itself.
