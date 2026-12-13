# Hermes with Neumann

A dedicated Hermes work profile can act as an Engineer when the host, model
routes, tools and storage are approved. Use a separate profile and separate
vault for personal work. Keep personal credentials, history, memory and
models out of the work environment.

## Configure a work profile

1. Follow the [work setup](work-setup.md). Use a supported, reviewed Hermes
   release. Create a dedicated [profile](https://hermesagent.com/docs/user-guide/profiles)
   on company storage. Set `NEUMANN_VAULT` explicitly in its process environment.
   Confirm `neumann status` resolves the intended work vault from the worker.
   Keep all session history, memories and backups inside the approved boundary.
2. Configure the internal endpoint for every relevant model call. Check
   [fallback chains](https://hermesagent.com/docs/user-guide/features/fallback-providers),
   auxiliary calls, compression, background reviews, delegated jobs and cron.
   Disable external memory providers, public skill installs, unapproved tools
   and outbound integrations. Restrict egress and credentials at the host.
   Verify that an unavailable endpoint fails closed using synthetic input.
3. Run `neumann skills paths` as the worker. Use the two returned absolute
   paths for `skills.external_dirs`. Mount the core and published vault
   skills read-only for workers. Keep drafts outside discoverable folders.
   Check for higher-priority local or project skills with the same names.
   [Hermes skills](https://hermesagent.com/docs/user-guide/features/skills)
   can be modified in place wherever process permissions allow.
4. Merge these settings into the work profile's configuration, substituting
   real paths. Keep manual action approvals. Protect configuration, policy,
   and published skills outside agent control. Write approvals alone do not
   restrict direct file or terminal edits.

```yaml
skills:
  external_dirs:
    - /approved/neumann/agent-core/skills
    - /approved/work-vault/skills
  write_approval: true
memory:
  write_approval: true
approvals:
  mode: manual
```

5. With the work profile's home selected, install the managed instructions
   using `neumann instructions install --file "${HERMES_HOME:?select the work profile}/SOUL.md"` **only
   after checking that HERMES_HOME points to the dedicated work profile**.
   Alternatively start in the work vault and load its AGENTS.md. Check
   [Hermes context precedence](https://hermesagent.com/docs/user-guide/features/context-files)
   and verify the instructions and skills actually load in a new session.
   For an explicit profile, check the instruction file and both paths from
   its configuration. Replace the example paths before running this command.

```sh
neumann doctor --instructions-file "${HERMES_HOME:?select the work profile}/SOUL.md" \
  --external-dir /approved/neumann/agent-core/skills \
  --external-dir /approved/work-vault/skills
```

This checks the supplied paths and managed block. It cannot establish which
profile the running worker loaded, its other local skills, model routing or
permissions.

## Trial and handoff

- Rehearse the [cross-agent handoff](experience.md) on synthetic data. Have
  Hermes perform a permitted read-only check and a second harness retrieve
  the report. Confirm a blocked attempt stays visible after a successful retry.
- Give recurring checks to the Hermes Engineer. Give interactive code changes
  to individual coding sessions. Use a separate Librarian session for
  `neumann experience review` and evidence-backed proposals. Treat private
  Hermes suggestions as candidates. Never auto-publish them to other agents.
- Compare `neumann eval grade <answers.yaml> --label hermes --record` on the
  same known-answer questions as other harnesses. Inspect outcomes and failures
  with `neumann experience stats <workflow> --agent hermes-ops`. Test the
  promotion, verification and learner safeguards before granting more access.
- Use an approved persistent host for scheduled checks. The
  [Feishu gateway](https://hermesagent.com/docs/user-guide/messaging/feishu)
  is optional. Enabling a bot, authorizing senders, issuing credentials and
  scheduling jobs are separate deployment decisions. Start read-only and
  retain all release approvals.

If the trial fails, stop the worker, disable its integrations and remove
the profile's access. Keep approved experience in the work vault.
