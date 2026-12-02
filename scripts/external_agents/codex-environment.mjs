// Desktop runtime flags describe the parent app, not this standalone Codex.
for (const key of Object.keys(process.env)) {
  if (key.startsWith('CODEX_') && key !== 'CODEX_HOME') delete process.env[key];
}
