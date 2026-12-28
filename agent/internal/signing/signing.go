// Package signing signs and verifies the checksum file of a release.
package signing

import (
	"crypto/ed25519"
	"errors"
)

// Sign returns the content of the signature file for a checksum file.
func Sign(private ed25519.PrivateKey, sums []byte) []byte { return nil }

// Verify reports whether signature, the content of a signature file, was made
// for sums by the holder of publicKey.
func Verify(publicKey string, sums, signature []byte) error {
	return errors.New("not implemented")
}
