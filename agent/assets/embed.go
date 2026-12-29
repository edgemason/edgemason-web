package assets

import "embed"

//go:embed pyproject.toml bench.py
var BenchFS embed.FS

// PipelineFS is the scan pipeline. Files are named one by one because embedding
// a folder skips names starting with "_", such as __init__.py.
//
//go:embed pipeline/pyproject.toml pipeline/uv.lock
//go:embed pipeline/edgemason_pipeline/__init__.py pipeline/edgemason_pipeline/calibration.py
//go:embed pipeline/edgemason_pipeline/checks.py pipeline/edgemason_pipeline/dataset.py
//go:embed pipeline/edgemason_pipeline/driver.py pipeline/edgemason_pipeline/evaluate.py
//go:embed pipeline/edgemason_pipeline/gate.py pipeline/edgemason_pipeline/inputs.py
//go:embed pipeline/edgemason_pipeline/memory.py
//go:embed pipeline/edgemason_pipeline/quantize.py pipeline/edgemason_pipeline/sensitivity.py
var PipelineFS embed.FS
