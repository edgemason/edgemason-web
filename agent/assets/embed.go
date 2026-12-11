package assets

import "embed"

//go:embed pyproject.toml bench.py
var BenchFS embed.FS
