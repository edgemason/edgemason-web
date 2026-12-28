// Package signing signs and verifies the checksum file of a release.
//
// A release carries SHA256SUMS and SHA256SUMS.sig, an Ed25519 signature of it
// made on the maintainer's own computer. The private key is never on GitHub.
package signing

import (
	"bytes"
	"crypto/ed25519"
	"encoding/base64"
	"errors"
	"fmt"
	"strings"
)

// Sign returns the content of the signature file for a checksum file.
func Sign(private ed25519.PrivateKey, sums []byte) []byte {
	return []byte(base64.StdEncoding.EncodeToString(ed25519.Sign(private, sums)) + "\n")
}

// ParsePublicKey reads a public key in the form it is built into the agent.
func ParsePublicKey(text string) (ed25519.PublicKey, error) {
	if text == "" {
		return nil, errors.New("no release signing key is built in")
	}
	key, err := base64.StdEncoding.DecodeString(text)
	// An all-zero key accepts forged signatures.
	if err != nil || len(key) != ed25519.PublicKeySize || bytes.Equal(key, make([]byte, ed25519.PublicKeySize)) {
		return nil, fmt.Errorf("%q is not a release signing key", text)
	}
	return key, nil
}

// Verify reports whether signature, the content of a signature file, was made
// for sums by the holder of publicKey. It fails when there is no usable key.
// The agent passes PublicKey.
func Verify(publicKey string, sums, signature []byte) error {
	key, err := ParsePublicKey(publicKey)
	if err != nil {
		return err
	}
	text := strings.TrimSpace(string(signature))
	if text == "" {
		return errors.New("the checksum file has no signature")
	}
	raw, err := base64.StdEncoding.DecodeString(text)
	if err != nil || !ed25519.Verify(key, sums, raw) {
		return errors.New("the signature does not match the checksum file")
	}
	return nil
}
