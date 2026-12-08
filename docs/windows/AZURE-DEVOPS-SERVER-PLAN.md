# Azure DevOps Server support: investigation

Status: investigated 2026-12-06, not started. Tracked as W-185 in `OPEN-WORK.md`.

Ships behind the `azure_devops_server` release flag, default off (`OMNIGENT_FEATURES=azure_devops_server`
on the server and the host). With it off, `OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS` is ignored.

## Summary

Feasible, and almost all of it fits inside the existing Azure DevOps provider, so it is a
good upstream candidate. Omnigent does not create pull requests itself: the agent runs
`gh` or `az repos pr` in its shell, and Omnigent watches that and shows a PR panel. On
Azure DevOps Server, "use DevOps where we use `gh` today" therefore means:

- the PR panel and PR observer must recognise Server URLs;
- agents need guidance on what to run instead of `gh`.

Plain git keeps working unchanged.

## Current state

- **Provider registry:** `omnigent/git_providers/__init__.py` loads the GitHub, GitLab and
  Azure DevOps providers. Extra hosts come from `OMNIGENT_GIT_PROVIDER_<ID>_HOSTS`
  (`EnvInstances`).
- **Provider-neutral paths:** remote and PR URL resolution, the PR panel
  (`runner/pr_resource.py`, through `load_facet(provider, "pull_requests")`), the session PR
  store and read-only code hosts.
- **Azure DevOps Services provider:**
  - `git_providers/azure_devops.py` parses `dev.azure.com` and `*.visualstudio.com` HTTPS
    URLs and `ssh.dev.azure.com` SSH URLs. Those hosts are hard-coded, and URLs with a port
    are rejected.
  - `runner/azure_devops_client.py` is a read-only REST client on api-version `7.1`. It
    refuses any host other than `dev.azure.com`.
  - It authenticates with, in order: a token file, `AZURE_DEVOPS_EXT_PAT`, or an Entra token
    from `az account get-access-token`.
  - `runner/git_providers/azure_devops_observer.py` recognises `az repos pr` commands and PR
    URLs in tool output.
  - `docs/AZURE_DEVOPS.md` states that Server is not supported.
- **GitHub only:**
  - stacks, reviews, CI failures and image handling (`runner/github_*.py`);
  - the `git`/`gh` shell policy (`policies/builtins/github.py`);
  - the GitHub App flows;
  - the skills that tell agents to run `gh` (`resources/skills/workflow`,
    `resources/skills/save-workflow`, `resources/proactive/bundle`).
- **Not usable here:** `git_providers/code_host_instances.py` only accepts the `github`
  provider, so it is not the route.

## Gaps for Server

- **URL shape.** `https://<server>[:port]/[tfs/]<collection>/<project>/_git/<repo>` has a
  collection segment and an optional `/tfs` folder. SSH URLs look like
  `ssh://<server>:22/<collection>/<project>/_git/<repo>`.
- **REST base and versions.** Each server needs its own REST base URL. The maintainer runs
  the current Azure DevOps Server (the yearless release, build 20.0, GA December 2025, on
  Microsoft's Modern Lifecycle). Microsoft maps REST API 7.2 to that release, so the
  provider's `7.1` should work unchanged. Confirm once against the server. A per-host
  version setting is still needed only for older servers (2019 uses 5.0, 2020 uses 6.0,
  2022 uses 7.0).
- **Authentication.**
  - A PAT works on Server with the same Basic header.
  - Entra tokens do not apply on Server.
  - NTLM/Kerberos sign-in needs a PAT or extra client support.
- **`az devops` CLI.** It is officially Services only. Logging in with a PAT against a
  Server collection is reported to work but is unverified.
- **TLS.** Internal certificate authorities already work through `SSL_CERT_FILE` or the
  system trust store (`util/tls.py`).

## Proposed design

1. **Configured Server hosts.** Reuse `OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS` (read only while
   the `azure_devops_server` flag is on) for Server
   hosts, with an optional `/tfs` prefix and API version per host. `matches_host` also
   accepts configured hosts, the way the GitLab provider does.
2. **Repository identity.** `AzureRepo` gains `base_url` and `collection`. The Services
   output (`dev.azure.com` URLs and identities) stays byte-for-byte unchanged.
3. **URL parsing.** Parse the collection segment, an optional `tfs/` prefix and ports, but
   only for configured hosts. Add the Server SSH form.
4. **REST client.** `AzureDevOpsClient(base_url, token, api_version)`. Its host check
   accepts the configured host, it skips the Entra token source on Server, and it allows a
   PAT per host.
5. **Observer.** Recognise configured hosts and collection paths.
6. **Agent guidance.** Explain what to use instead of `gh` on Server:
   - `az repos pr` after `az devops login` with a PAT, if that works on the target server;
   - otherwise REST with a PAT, using `curl` or `Invoke-RestMethod` against
     `.../_apis/git/repositories/<repo>/pullrequests`.
7. **Docs.** Update `docs/AZURE_DEVOPS.md` and `feature-map/azure-devops.md`.

## Size and fit

- **Source:** about 4 files and 300–500 lines.
- **Tests:** extend the existing URL, client and observer tests (mocked transports), about
  400–700 lines.
- **Fit:** everything is generic, so it can go upstream without fork patches.
- **Risks:**
  - changing stored PR identities, which must not happen for Services;
  - API version drift between Server releases;
  - no Server to test against in CI.

## Questions for the maintainer

1. Answered: the latest Azure DevOps Server (the yearless release). Still check that
   api-version `7.1` and `7.1-preview.1` answer on it.
2. What is the URL layout: is there a `/tfs` folder, which collections, and which ports?
3. How do users sign in: is a PAT acceptable, or is domain sign-in required? Does
   `az devops login` with a PAT work against the server?
4. Is a read-only PR panel enough, or should Omnigent create PRs and show build results?
5. Is git used over SSH, and on which port?
6. Is the internal certificate authority already in the Windows trust store?
7. Should this go upstream or stay in the fork?
