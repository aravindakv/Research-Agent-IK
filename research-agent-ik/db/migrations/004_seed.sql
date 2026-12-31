-- Seed tenants, releases, users (password for every seed user: "pass"), and the source registry.
INSERT INTO core.tenants (tnt_id, name, tier, rate_limit_rpm, daily_budget_usd) VALUES
  ('acme-motors', 'Acme Motors', 'enterprise', 120, 20),
  ('zenith-auto', 'Zenith Auto', 'standard', 60, 5);

INSERT INTO core.releases (tnt_id, release_id, name, released_at) VALUES
  ('acme-motors', 'R24.3', 'Release 24.3', '2024-11-15'),
  ('acme-motors', 'R25.1', 'Release 25.1', '2025-05-20'),
  ('acme-motors', 'R25.2', 'Release 25.2', '2025-11-18'),
  ('zenith-auto', 'Z1.0', 'Zenith 1.0', '2025-03-01'),
  ('zenith-auto', 'Z1.1', 'Zenith 1.1', '2025-09-01');

INSERT INTO core.source_registry (source, kind, parser, chunker, display_name) VALUES
  ('wiki', 'both', 'wiki', 'markdown', 'Wiki'),
  ('wiki-public', 'folder', 'wiki', 'markdown', 'Wikipedia background'),
  ('jira', 'both', 'jira', 'jira', 'Jira'),
  ('meetings', 'both', 'meetings', 'meetings', 'Meeting notes'),
  ('products', 'both', 'products', 'products', 'Product catalog'),
  ('roadmaps', 'folder', 'markdown', 'markdown', 'Roadmaps'),
  ('reports', 'folder', 'reports', 'markdown', 'Status reports'),
  ('signals', 'folder', 'signals', 'single', 'VSS signal catalog'),
  ('sdv-services', 'folder', 'sdv-services', 'single', 'SDV service catalog'),
  ('pipelines', 'folder', 'pipelines', 'single', 'CI/CD and OTA pipelines'),
  ('web', 'live_tool', 'web', 'tokens', 'External web');