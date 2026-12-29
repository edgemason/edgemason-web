def gate_candidate(
    recipe: str,
    artifact_size_bytes: int | None,
    ram_available_mb: float | None,
    unquantizable_op: str | None,
) -> str | None:
    if recipe != "fp32" and unquantizable_op is not None:
        return f"op_not_quantizable: {unquantizable_op}"
    if ram_available_mb is not None and artifact_size_bytes is not None:
        size_mb = artifact_size_bytes / (1024 * 1024)
        if size_mb > ram_available_mb:
            return "exceeds_device_ram"
    return None
