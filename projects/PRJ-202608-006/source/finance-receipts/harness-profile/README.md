# Finance Harness profile

This package adds a separate DeepSeek Harness finance profile with exactly seven `finance.*` tools. The tools call only `http://127.0.0.1:8765/api/v1/harness`, return desensitized summaries, and can append only a controlled classification candidate. They cannot confirm, archive, publish a final export, delete, pay, file tax, read credentials, or invoke arbitrary SQL, shell, URL, or filesystem operations.

The profile composes the rc.7 runtime's base and Web bundles so host-plane model tools remain disabled, then selects the finance agent preset. The preset contains only its persona, basic context compaction, and `@weizhi/finance-tools`.

## Install

Run the following only after the focused Python and Node tests pass and sufficient space is available on the Harness volume:

```powershell
Set-Location .\harness-profile\finance-tools
npm.cmd ci
npm.cmd test
npm.cmd run build
Set-Location ..\..
.\scripts\Install-HarnessFinanceProfile.ps1
```

The installer verifies that the top-level runtime dependency is still exactly `@deepseek-ai/dsh` `0.1.0-rc.7`. It manages only marked `home/profiles/finance` and `home/.agent-presets/finance` directories and stops on an unmarked collision. It validates every existing path component without following reparse points, rejects multiply-linked or unexpected managed files, stages and validates the rc.7 plugin before publication, and writes ownership markers last. Each invocation owns only its GUID-named stage and publish roots; prior and failed-new pairs remain inside that publish root. Cleanup authenticates the root and owner-marker identities, walks the expected tree without following links, rechecks every entry before literal bottom-up deletion, and never scans or adopts an older look-alike sibling. A failed replacement attempts both withdrawals and both restorations independently, restores the prior validated pair by same-volume atomic rename when safe, and removes the current operation roots; a fresh handled failure leaves neither target nor operation artifact.

The integrity trust anchor is the reviewed SHA-256 set embedded in both tracked scripts, not the installed manifest. Those constants pin the tracked profile patch, agent preset, finance-tools package/lock/source, and deterministic build outputs. Installation records the corresponding deployed hashes in `.finance-integrity.json`; before credential access, the launcher independently authenticates the trusted project inputs, the exact managed tree and ownership markers, the profile/preset/plugin identities, the manifest, and every deployed payload hash. Changing a reviewed input requires updating both script anchors in the same reviewed change after tests and a deterministic build.

## Start

Start the loopback finance API separately on `127.0.0.1:8765`, then run:

```powershell
.\scripts\Start-HarnessFinance.ps1
```

Only after integrity verification succeeds does the launcher read `harness-api-token` once through `finance-receipts secrets get-harness-token`, place it in the hidden child process environment, and clear the parent variable immediately. It does not accept a plaintext or environment fallback.

Real model/provider calls remain outside local acceptance. A controlled `ToolRuntime` registry test proves the seven-tool runtime surface without starting a model or provider.
