package signing_test

import (
	"crypto/ed25519"
	"encoding/base64"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/signing"
)

const sums = "0f0f  edgemason-agent-linux-amd64\n"

// testKey is a throwaway key pair, its public half as it is built into the agent.
func testKey(t *testing.T) (string, ed25519.PrivateKey) {
	t.Helper()
	public, private, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	return base64.StdEncoding.EncodeToString(public), private
}

func TestVerifyAcceptsTheSignedChecksumFile(t *testing.T) {
	public, private := testKey(t)
	signature := signing.Sign(private, []byte(sums))

	if err := signing.Verify(public, []byte(sums), signature); err != nil {
		t.Fatal(err)
	}
}

func TestVerifyRejects(t *testing.T) {
	public, private := testKey(t)
	otherPublic, _ := testKey(t)
	signature := signing.Sign(private, []byte(sums))

	for name, tc := range map[string]struct {
		key       string
		sums      string
		signature []byte
	}{
		"a changed checksum file": {public, "1f0f  edgemason-agent-linux-amd64\n", signature},
		"a wrong key":             {otherPublic, sums, signature},
		"a missing signature":     {public, sums, nil},
		"an empty signature file": {public, sums, []byte("\n")},
		"a damaged signature":     {public, sums, []byte("not base64")},
		"no built-in key":         {"", sums, signature},
		"a key of the wrong size": {"c2hvcnQ=", sums, signature},
		"an all-zero key":         {base64.StdEncoding.EncodeToString(make([]byte, 32)), sums, signature},
	} {
		t.Run(name, func(t *testing.T) {
			if err := signing.Verify(tc.key, []byte(tc.sums), tc.signature); err == nil {
				t.Fatal("accepted")
			}
		})
	}
}
