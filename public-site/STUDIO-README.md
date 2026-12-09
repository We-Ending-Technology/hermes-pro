# WET Site Studio — foundation

## Current scope
This branch introduces a local-only draft editor at `/studio.html` and a versioned JSON content model at `/site.config.json`.

The editor supports:
- Editing the site name, hero copy and core palette.
- Toggling sections in a draft preview.
- Saving drafts in the current browser using localStorage.
- Importing and exporting JSON drafts.

## Explicit limitations
This is **not** a CMS and does not publish changes. It does not write to GitHub, Render, Supabase, the production site, or Hermes APIs. The preview is a local representation, not a preview of the production HTML. No credentials or secrets belong in the JSON file or browser storage.

## Required next implementation stages
1. Add authenticated server-side draft storage with per-user authorization and audit logs.
2. Connect the draft model to the public site's rendering layer.
3. Add version history, restore, validation and isolated preview deployments.
4. Add a Hermes Site Engineer toolset with scoped repository access, patch generation and tests.
5. Require explicit approval for production deploys, destructive changes, secret changes, and any action with a cost.
6. Add automated accessibility, responsive, link, security and build checks before publish.

## Deployment safety
Keep this work on a feature branch until reviewed. Do not change production Render settings or secrets as part of this foundation.
