package signing

// PublicKey is the release signing key that the agent trusts. It is empty until
// agent/scripts/release-key.sh writes it, and an empty key verifies nothing.
var PublicKey = ""
