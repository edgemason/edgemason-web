// Command releasetool makes the release signing key and signs releases. It runs
// on the maintainer's computer and is not part of a release. The scripts
// release-key.sh and sign-release.sh in agent/scripts are how to use it.
package main

import (
	"crypto/ed25519"
	"encoding/base64"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"

	"github.com/MayankDew08/edgemason-web/agent/internal/signing"
)

const usage = `usage:
  releasetool keygen [-replace] <new private key file> <key.go to write>
  releasetool check-key
  releasetool sign <private key file> <checksum file>
  releasetool verify <checksum file>`

const keySource = `package signing

// PublicKey is the release signing key that the agent trusts. It is empty until
// agent/scripts/release-key.sh writes it, and an empty key verifies nothing.
var PublicKey = %q
`

func run(args []string, out io.Writer) error {
	if len(args) == 0 {
		return errors.New(usage)
	}
	command, args := args[0], args[1:]
	replace := command == "keygen" && slices.Contains(args, "-replace")
	if replace {
		args = slices.DeleteFunc(args, func(arg string) bool { return arg == "-replace" })
	}
	switch {
	case command == "keygen" && len(args) == 2:
		return keygen(args[0], args[1], replace, out)
	case command == "check-key" && len(args) == 0:
		_, err := signing.ParsePublicKey(signing.PublicKey)
		return err
	case command == "sign" && len(args) == 2:
		return sign(args[0], args[1])
	case command == "verify" && len(args) == 1:
		return verify(args[0])
	}
	return errors.New(usage)
}

// keygen writes a new private key to privatePath and its public half into the
// source file of the agent.
func keygen(privatePath, sourcePath string, replace bool, out io.Writer) error {
	if signing.PublicKey != "" && !replace {
		return errors.New("the agent already has a release signing key. Installed agents trust only that one, " +
			"so replace it only if it is lost or leaked, with -replace")
	}
	public, private, err := ed25519.GenerateKey(nil)
	if err != nil {
		return err
	}
	file, err := os.OpenFile(privatePath, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return err
	}
	_, err = fmt.Fprintln(file, base64.StdEncoding.EncodeToString(private.Seed()))
	if err := errors.Join(err, file.Close()); err != nil {
		return err
	}
	source := fmt.Sprintf(keySource, base64.StdEncoding.EncodeToString(public))
	if err := os.WriteFile(sourcePath, []byte(source), 0o644); err != nil {
		return err
	}
	fmt.Fprintf(out, "Private key: %s\nPublic key written to %s\n", privatePath, sourcePath)
	return nil
}

// sign writes <sumsPath>.sig, but only with the key that the agents trust.
func sign(privatePath, sumsPath string) error {
	text, err := os.ReadFile(privatePath)
	if err != nil {
		return err
	}
	seed, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(text)))
	if err != nil || len(seed) != ed25519.SeedSize {
		return fmt.Errorf("%s is not a release private key", privatePath)
	}
	sums, err := os.ReadFile(sumsPath)
	if err != nil {
		return err
	}
	signature := signing.Sign(ed25519.NewKeyFromSeed(seed), sums)
	if err := signing.Verify(signing.PublicKey, sums, signature); err != nil {
		return fmt.Errorf("%s is not the key the agents trust: %w", privatePath, err)
	}
	return os.WriteFile(sumsPath+".sig", signature, 0o644)
}

// verify checks <sumsPath>.sig as the agent does.
func verify(sumsPath string) error {
	sums, err := os.ReadFile(sumsPath)
	if err != nil {
		return err
	}
	signature, err := os.ReadFile(sumsPath + ".sig")
	if err != nil {
		return err
	}
	return signing.Verify(signing.PublicKey, sums, signature)
}

func main() {
	if err := run(os.Args[1:], os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
