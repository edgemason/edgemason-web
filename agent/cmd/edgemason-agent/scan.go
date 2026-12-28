package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/agentfile"
	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
	"github.com/MayankDew08/edgemason-web/agent/internal/pysetup"
	"github.com/MayankDew08/edgemason-web/agent/internal/selfupdate"
	"github.com/MayankDew08/edgemason-web/agent/internal/signing"
)

const (
	windowTitle = "EdgeMason"
	startAgain  = "press Start again on the job page to continue"
	// Copies left by a test that was never finished.
	abandonedAfter = 7 * 24 * time.Hour
)

type scanDeps struct {
	installation
	dialogs  dialogs
	driver   pipelineDriver
	dataDir  string // job folders go in its "jobs" folder
	client   *http.Client
	checkIn  time.Duration
	stall    time.Duration
	lockPoll time.Duration // how often a waiting test looks at the lock
	// The first pause before an upload is tried again; each next one is double.
	retryWait time.Duration
	tokenWait time.Duration // how long a refused token waits for a newer one
}

func defaultScanDeps() (scanDeps, error) {
	data, err := pysetup.DataDir()
	if err != nil {
		return scanDeps{}, err
	}
	exe, err := os.Executable()
	if err != nil {
		return scanDeps{}, err
	}
	return scanDeps{
		installation: installation{
			goos: runtime.GOOS,
			exe:  exe,
			release: selfupdate.Release{
				URL: releaseURL, PublicKey: signing.PublicKey, GOOS: runtime.GOOS, GOARCH: runtime.GOARCH,
			},
		},
		dialogs:   newDialogs(runtime.GOOS),
		driver:    installedDriver(runtime.GOOS),
		dataDir:   data,
		client:    newScanHTTPClient(),
		checkIn:   60 * time.Second,
		stall:     2 * time.Minute,
		lockPoll:  time.Second,
		retryWait: 2 * time.Second,
		tokenWait: 10 * time.Second,
	}, nil
}

type chosenFiles struct{ model, dataset string }

// The chosen files changed while the test waited for its turn.
var errFilesChanged = errors.New("the files of this test changed while it was waiting")

type scanRun struct {
	deps    scanDeps
	stderr  io.Writer
	given   chosenFiles // from --model and --dataset
	approve string
	link    scanLink
	server  string
	api     *scanAPI
	job     scanJob
	stdout  io.Writer
	name    string         // of this test's folder and lock
	state   *scanState     // nil until this test has been started here
	windows sync.WaitGroup // messages left open while the test runs
}

// tell shows a message. With both files on the command line nobody is expected
// to be there to close a window.
func (r *scanRun) tell(format string, args ...any) {
	text := fmt.Sprintf(format, args...)
	fmt.Fprintln(r.stderr, text)
	if r.attended() {
		r.deps.dialogs.show(windowTitle, text)
	}
}

func (r *scanRun) attended() bool { return r.given.model == "" || r.given.dataset == "" }

func runScan(args []string, stdout, stderr io.Writer, deps scanDeps) (int, error) {
	flags := flag.NewFlagSet("scan", flag.ContinueOnError)
	flags.SetOutput(stderr)
	model := flags.String("model", "", "the model file, instead of asking for it")
	dataset := flags.String("dataset", "", "the dataset ZIP, instead of asking for it")
	approve := flags.String("approve-account", "", "approve this account without asking")
	if err := flags.Parse(args); err != nil {
		return 2, &usageError{msg: err.Error()}
	}
	if flags.NArg() != 1 {
		return 2, &usageError{msg: "scan needs exactly one link"}
	}
	deps.dialogs = boundedDialogs{deps.dialogs}
	r := &scanRun{deps: deps, stdout: stdout, stderr: stderr, approve: *approve}
	for _, f := range []struct {
		from string
		to   *string
	}{{*model, &r.given.model}, {*dataset, &r.given.dataset}} {
		if f.from == "" {
			continue
		}
		abs, err := filepath.Abs(f.from)
		if err != nil {
			return 2, err
		}
		*f.to = abs
	}
	// Messages left open stay until the user has closed them.
	defer r.windows.Wait()
	if err := r.perform(context.Background(), flags.Arg(0)); err != nil {
		var next *handOff
		if errors.As(err, &next) {
			// This test's locks are released by now, for the other agent to take.
			return r.continueIn(next.agent, args[:len(args)-1])
		}
		if errors.Is(err, errDialogCanceled) {
			fmt.Fprintln(stderr, "Nothing was uploaded.")
		} else {
			r.tell("%v", err)
		}
		return 1, nil
	}
	return 0, nil
}

func (r *scanRun) perform(ctx context.Context, rawLink string) error {
	var err error
	if r.link, err = parseScanLink(rawLink); err != nil {
		return err
	}
	if r.server, err = loadScanServer(r.deps.goos); err != nil {
		return errors.New("this computer is not set up for EdgeMason; run the install command shown on the website")
	}
	r.name = r.jobName()
	r.removeAbandoned()
	r.api = &scanAPI{
		client: r.deps.client,
		url:    r.server + "/api/v1/agent/jobs/" + strconv.FormatInt(r.link.jobID, 10),
		token:  r.link.token,
		stall:  r.deps.stall,
	}
	if r.job, err = r.api.job(ctx); err != nil {
		switch {
		case errors.Is(err, errBadToken):
			return errors.New("this link no longer works; press Start again on the job page")
		case errors.Is(err, errJobNotActive):
			// A scan of it that is still running clears up after itself.
			if release, err := tryLock(r.jobLock(r.name)); err == nil {
				removeJobDir(r.jobDir())
				release()
			}
			return errJobNotActive
		}
		return fmt.Errorf("the EdgeMason server could not be reached: %w", err)
	}
	release, err := tryLock(r.jobLock(r.name))
	if errors.Is(err, errLockHeld) {
		// The computer may only have been asleep, and this link has just ended
		// the token of the scan that is running.
		if err := r.saveToken(); err != nil {
			return err
		}
		r.tell("This test is already running.")
		return nil
	}
	if err != nil {
		return err
	}
	defer release()
	// Only a token handed over from now on is newer than this one.
	if err := os.Remove(r.tokenFile()); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	if err := r.approveAccount(); err != nil {
		return err
	}
	missing := r.missing()
	if len(missing) == 0 {
		removeJobDir(r.jobDir())
		r.tell("This computer's part of the test is done. Your Pi does the rest; see the job page.")
		return nil
	}
	for {
		files, err := r.savedFiles()
		if err != nil {
			return err
		}
		if r.state != nil && r.workDone() {
			// Its models come from one version, so that one finishes it.
			kept, err := r.updater().keptAgent(ctx, r.state.AgentVersion)
			if err != nil {
				return err
			}
			if kept != "" {
				return &handOff{kept}
			}
		}
		if r.state == nil {
			if files, err = r.chooseFiles(ctx); err != nil {
				return err
			}
		}
		if err = r.prepare(ctx, files, missing); !errors.Is(err, errFilesChanged) {
			return err
		}
		// savedFiles now says what the change means for this test.
		r.state = nil
	}
}

// missing is what the server still needs. Its answer wins over state.json.
func (r *scanRun) missing() map[string]bool {
	missing := map[string]bool{}
	for _, c := range r.job.Candidates {
		if !c.Uploaded && c.Status == "pending" {
			missing[c.Recipe] = true
		}
	}
	if !r.job.InputsUploaded {
		missing["inputs"] = true
	}
	return missing
}

// uploadedSomething reports whether the server holds any result of this test.
func (r *scanRun) uploadedSomething() bool {
	for _, c := range r.job.Candidates {
		if c.Uploaded || c.Status != "pending" {
			return true
		}
	}
	return r.job.InputsUploaded
}

// savedFiles resumes a test started here before, if its files are unchanged.
// Models made from different files must never meet in one test, so a test with
// uploads and no record of their files here cannot be added to.
func (r *scanRun) savedFiles() (chosenFiles, error) {
	state, err := loadState(r.jobDir())
	if err != nil {
		return chosenFiles{}, err
	}
	if state == nil {
		if r.uploadedSomething() {
			return chosenFiles{}, errors.New("this computer has no record of the model and dataset this test" +
				" started with, and parts of it are already uploaded. Press Start again on the computer that" +
				" started it, or cancel the test and create a new one")
		}
		return chosenFiles{}, nil
	}
	files := chosenFiles{model: state.Model.Path, dataset: state.Dataset.Path}
	if r.given.model != "" {
		files.model = r.given.model
	}
	if r.given.dataset != "" {
		files.dataset = r.given.dataset
	}
	if state.Model.is(files.model) && state.Dataset.is(files.dataset) {
		r.state = state
		return files, nil
	}
	if r.uploadedSomething() {
		return chosenFiles{}, fmt.Errorf("the model or dataset of this test has changed or is gone, and parts of it"+
			" are already uploaded. Put the original files back (%s and %s) and press Start again,"+
			" or cancel the test and create a new one", state.Model.Path, state.Dataset.Path)
	}
	r.tell("The files of this test have changed or are gone, so it starts over.")
	return chosenFiles{}, r.emptyJobDir()
}

// emptyJobDir removes what was built, but keeps a token handed over meanwhile.
func (r *scanRun) emptyJobDir() error {
	entries, err := os.ReadDir(r.jobDir())
	if err != nil {
		return err
	}
	for _, entry := range entries {
		if entry.Name() != "token" {
			if err := os.RemoveAll(filepath.Join(r.jobDir(), entry.Name())); err != nil {
				return err
			}
		}
	}
	return nil
}

// approveAccount stops a stranger's link to their own test from receiving this
// user's model.
func (r *scanRun) approveAccount() error {
	path, err := scanConfigPath(r.deps.goos)
	if err != nil {
		return err
	}
	path = filepath.Join(filepath.Dir(path), "accounts.json")
	approved := map[string][]string{} // server -> emails
	data, err := os.ReadFile(path)
	if err == nil {
		err = json.Unmarshal(data, &approved)
	}
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("read %s: %w", path, err)
	}
	email, known := r.job.AccountEmail, approved[r.server]
	if slices.Contains(known, email) {
		return nil
	}
	if r.approve != email {
		question := fmt.Sprintf("Tests from %s will use this computer. Is this your EdgeMason account?", email)
		if len(known) > 0 {
			question = fmt.Sprintf("This test belongs to %s, not %s. Your model would be sent to that account."+
				" Continue only if you know it.", email, strings.Join(known, " or "))
		}
		if !r.deps.dialogs.confirm(windowTitle, question) {
			return fmt.Errorf("the account %s was not approved, so nothing was uploaded", email)
		}
	}
	approved[r.server] = append(known, email)
	data, err = json.MarshalIndent(approved, "", "  ")
	if err != nil {
		return err
	}
	return agentfile.WriteAtomically(path, data, 0o600)
}

// chooseFiles returns files that pass the checks, asking for those the command
// line does not give.
func (r *scanRun) chooseFiles(ctx context.Context) (chosenFiles, error) {
	test := fmt.Sprintf("Test %d, Pi %q", r.link.jobID, r.job.DeviceName)
	if r.given.model == "" || r.given.dataset == "" {
		r.deps.dialogs.show(windowTitle, test+"\n\nChoose the files for this test:\n"+
			"1. The model: one ONNX file (.onnx).\n"+
			"2. The dataset: a ZIP with calibration/ and eval/ folders, each holding one folder per class"+
			" (the same classes), at least 100 calibration images, and no image in both.\n\n"+
			"Your dataset stays on this computer.")
	}
	pick := func(given, title string, kind fileKind) (string, error) {
		if given != "" {
			return given, nil
		}
		return r.deps.dialogs.chooseFile(test+": "+title, kind)
	}
	for {
		var files chosenFiles
		var err error
		if files.model, err = pick(r.given.model, "choose the model (.onnx)", modelFile); err != nil {
			return files, err
		}
		problem := r.tooLarge(files.model)
		if problem == nil {
			if files.dataset, err = pick(r.given.dataset, "choose the dataset (ZIP)", datasetFile); err != nil {
				return files, err
			}
			problem = r.check(ctx, files)
			var rejected *driverError
			if problem != nil && !errors.As(problem, &rejected) {
				return files, problem // the pipeline itself does not work
			}
		}
		if problem == nil {
			return files, nil
		}
		if r.given.model != "" && r.given.dataset != "" {
			return files, problem
		}
		r.tell("%v", problem)
	}
}

func (r *scanRun) tooLarge(model string) error {
	info, err := os.Stat(model)
	if err != nil {
		return &driverError{err.Error()}
	}
	if r.job.MaxModelBytes > 0 && info.Size() > r.job.MaxModelBytes {
		return &driverError{fmt.Sprintf("%s is larger than the %d MB the server accepts",
			filepath.Base(model), r.job.MaxModelBytes>>20)}
	}
	return nil
}

// resumeArgs make the driver reuse the saved ranking and build only the recipes
// in build.
func (r *scanRun) resumeArgs(dir string, build []string) ([]string, error) {
	var args []string
	if len(build) < len(r.job.Candidates) {
		args = append(args, "--only", strings.Join(build, ","))
	}
	if r.state.Ranking != nil {
		path := filepath.Join(dir, "ranking.json")
		if err := agentfile.WriteAtomically(path, r.state.Ranking, 0o600); err != nil {
			return nil, err
		}
		args = append(args, "--ranking-file", path)
	}
	return args, nil
}

func (r *scanRun) driverArgs(files chosenFiles, workDir string) []string {
	args := []string{
		"--model", files.model, "--dataset", files.dataset,
		"--preprocess-mode", r.job.PreprocessMode,
		"--work-dir", workDir, "--log-file", filepath.Join(workDir, "scan.log"),
	}
	if r.job.RAMAvailableMB != nil {
		args = append(args, "--ram-available-mb", strconv.FormatFloat(*r.job.RAMAvailableMB, 'f', -1, 64))
	}
	return args
}

// check runs the file checks alone, before the test is marked as started.
func (r *scanRun) check(ctx context.Context, files chosenFiles) error {
	dir, err := os.MkdirTemp("", "edgemason-check-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	fmt.Fprintln(r.stdout, "Checking the files.")
	return runDriver(ctx, r.deps.driver, append(r.driverArgs(files, dir), "--check-only"), func(driverMessage) {})
}

// jobName is unique on this computer; job numbers are only unique on one server.
func (r *scanRun) jobName() string {
	sum := sha256.Sum256([]byte(r.server))
	return fmt.Sprintf("%x-%d", sum[:4], r.link.jobID)
}

func (r *scanRun) jobDir() string { return filepath.Join(r.deps.dataDir, "jobs", r.name) }

// Locks live outside the job folders, which are deleted while they are held.
func (r *scanRun) jobLock(name string) string { return filepath.Join(r.deps.dataDir, "locks", name) }

func (r *scanRun) tokenFile() string { return filepath.Join(r.jobDir(), "token") }

func (r *scanRun) saveToken() error {
	if err := os.MkdirAll(r.jobDir(), 0o700); err != nil {
		return err
	}
	return agentfile.WriteAtomically(r.tokenFile(), []byte(r.link.token), 0o600)
}

// openJobFolder creates this test's folder.
func (r *scanRun) openJobFolder() (string, error) {
	dir := r.jobDir()
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	// A token handed over by a second launch is newer, so it stays.
	if _, err := os.Stat(r.tokenFile()); errors.Is(err, fs.ErrNotExist) {
		return dir, r.saveToken()
	}
	return dir, nil
}

// removeAbandoned deletes other job folders in which nothing changed for a week.
func (r *scanRun) removeAbandoned() {
	jobs := filepath.Join(r.deps.dataDir, "jobs")
	entries, err := os.ReadDir(jobs)
	if err != nil {
		return
	}
	for _, entry := range entries {
		if !entry.IsDir() || entry.Name() == r.name {
			continue
		}
		dir := filepath.Join(jobs, entry.Name())
		old := true
		_ = filepath.WalkDir(dir, func(_ string, d fs.DirEntry, err error) error {
			if err == nil {
				if info, err := d.Info(); err == nil && time.Since(info.ModTime()) < abandonedAfter {
					old = false
				}
			}
			return nil
		})
		if !old {
			continue
		}
		// A test that has waited for a week is not abandoned.
		if release, err := tryLock(r.jobLock(entry.Name())); err == nil {
			_ = os.RemoveAll(dir)
			release()
		}
	}
}

// takeTurn waits for the one lock that lets a scan use this computer. waiting
// is called once if another test holds it.
func (r *scanRun) takeTurn(ctx context.Context, waiting func()) (release func(), err error) {
	path := filepath.Join(r.deps.dataDir, "scan.lock")
	for first := true; ; first = false {
		release, err = tryLock(path)
		if !errors.Is(err, errLockHeld) {
			return release, err
		}
		if first {
			waiting()
		}
		select {
		case <-ctx.Done():
			return nil, context.Cause(ctx)
		case <-time.After(r.deps.lockPoll):
		}
	}
}

// removeJobDir deletes a test's folder. Windows keeps the files of a process
// that was just killed open for a moment, so it tries for a while.
func removeJobDir(dir string) {
	for range 50 {
		if os.RemoveAll(dir) == nil {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
}

// newerToken waits a moment for a token other than old to be saved. A second
// launch writes it just after the server has ended the old one.
func (r *scanRun) newerToken(ctx context.Context, old string) string {
	for deadline := time.Now().Add(r.deps.tokenWait); ; {
		data, err := os.ReadFile(r.tokenFile())
		if token := string(data); err == nil && token != old && scanTokenPattern.MatchString(token) {
			return token
		}
		if time.Now().After(deadline) {
			return ""
		}
		select {
		case <-ctx.Done():
			return ""
		case <-time.After(r.deps.tokenWait / 20):
		}
	}
}

// prepare runs the pipeline, uploads what it builds and checks in until the
// server has everything.
func (r *scanRun) prepare(ctx context.Context, files chosenFiles, missing map[string]bool) error {
	dir, err := r.openJobFolder()
	if err != nil {
		return err
	}
	if r.state == nil {
		state := &scanState{path: filepath.Join(dir, "state.json")}
		if state.Model, err = identify(files.model); err != nil {
			return err
		}
		if state.Dataset, err = identify(files.dataset); err != nil {
			return err
		}
		if err := state.update(func() {}); err != nil {
			return err
		}
		r.state = state
	}
	r.api.newer = r.newerToken
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	// A cancelled test or a dead token ends everything; anything else does not.
	stopOn := func(err error) {
		if errors.Is(err, errJobNotActive) || errors.Is(err, errBadToken) {
			cancel(err)
		}
	}

	var mu sync.Mutex
	step, recipe := "validating", ""
	report := func() {
		mu.Lock()
		s, rec := step, recipe
		mu.Unlock()
		// A lost connection must not stop a scan.
		stopOn(r.api.progress(ctx, s, rec))
	}
	checkCtx, stopCheckIn := context.WithCancel(ctx)
	var checkIns sync.WaitGroup
	checkIns.Add(1)
	go func() {
		defer checkIns.Done()
		ticker := time.NewTicker(r.deps.checkIn)
		defer ticker.Stop()
		for {
			select {
			case <-checkCtx.Done():
				return
			case <-ticker.C:
				report()
			}
		}
	}()
	defer func() { stopCheckIn(); checkIns.Wait() }()

	stopped := func(err error) error {
		switch {
		case errors.Is(err, errJobNotActive):
			removeJobDir(dir)
			return errJobNotActive
		case errors.Is(err, errBadToken):
			return fmt.Errorf("%w; %s", err, startAgain)
		}
		return err
	}
	release, err := r.takeTurn(ctx, func() {
		fmt.Fprintln(r.stdout, "Another test is running on this computer. Waiting for it to finish.")
		mu.Lock()
		step = "waiting"
		mu.Unlock()
		report()
	})
	if err != nil {
		return stopped(err)
	}
	defer release()
	// Only now, holding the lock, is no other test using what an update changes.
	if !r.workDone() {
		next, err := r.updater().updateTo(ctx, r.job.ExpectedAgentVersion, r.startedVersions())
		if next != "" {
			return &handOff{next}
		}
		if err != nil && ctx.Err() == nil {
			r.updateFailed(err)
		}
		if cause := context.Cause(ctx); cause != nil {
			return stopped(cause)
		}
		if err := r.state.update(func() { r.state.AgentVersion = doctor.AgentVersion }); err != nil {
			return err
		}
	}
	mu.Lock()
	step = "validating"
	mu.Unlock()

	// What was built before needs no pipeline, only sending.
	var saved []driverMessage
	var build []string
	for _, c := range r.job.Candidates {
		if !missing[c.Recipe] {
			continue
		}
		if m, ok := r.state.result(c.Recipe); ok {
			saved = append(saved, m)
		} else {
			build = append(build, c.Recipe)
		}
	}
	inputs := filepath.Join(dir, "inputs.npy")
	_, statErr := os.Stat(inputs)
	haveInputs := r.state.InputsBuilt && statErr == nil
	needPipeline := len(build) > 0 || missing["inputs"] && !haveInputs
	// The wait can have taken hours, and the pipeline reads the files only now.
	if needPipeline && !(r.state.Model.is(files.model) && r.state.Dataset.is(files.dataset)) {
		return errFilesChanged
	}

	sent := startDelivery(ctx, deliveryTarget{
		api: r.api, state: r.state, retryWait: r.deps.retryWait, inputsUploaded: r.job.InputsUploaded,
	}, missing, stopOn)
	// The pipeline writes the images again, so they are only sent once it has.
	sendSaved := func() {
		for _, m := range saved {
			sent.result(m)
		}
		saved = nil
	}

	var runErr, saveErr error
	if needPipeline {
		args, err := r.resumeArgs(dir, build)
		if err != nil {
			return err
		}
		runErr = runDriver(ctx, r.deps.driver, append(r.driverArgs(files, dir), args...), func(m driverMessage) {
			switch m.Type {
			case "breakpoint":
				mu.Lock()
				step, recipe = m.Step, m.Recipe
				mu.Unlock()
				fmt.Fprintln(r.stdout, strings.TrimSpace("Step: "+m.Step+" "+m.Recipe))
				report()
				saveErr = errors.Join(saveErr, r.state.update(func() {
					if m.BaselineAccuracy != nil {
						r.state.BaselineAccuracy, r.state.BaselineTop5 = m.BaselineAccuracy, m.BaselineTop5
					}
					if m.Ranking != nil {
						r.state.Ranking = m.Ranking
					}
					r.state.InputsBuilt = r.state.InputsBuilt || m.InputsPath != ""
				}))
				if m.InputsPath != "" {
					sent.inputs(m.InputsPath)
					sendSaved()
				}
			case "candidate":
				if !sent.wants(m.Recipe) {
					return
				}
				saveErr = errors.Join(saveErr, r.state.update(func() {
					if r.state.Candidates == nil {
						r.state.Candidates = map[string]savedCandidate{}
					}
					r.state.Candidates[m.Recipe] = savedCandidate{driverMessage: m}
				}))
				sent.result(m)
			}
		})
	} else {
		mu.Lock()
		step = "building"
		mu.Unlock()
		report()
		sent.inputs(inputs)
		sendSaved()
	}
	// A pipeline that failed ends the test, so nothing is sent a last time.
	sent.finish(runErr == nil)
	stopCheckIn()
	checkIns.Wait()
	if saveErr != nil {
		fmt.Fprintf(r.stderr, "The progress of this test could not be saved: %v\n", saveErr)
	}

	// Everything confirmed: a check-in that then found the test finished is fine.
	if sent.complete() {
		fmt.Fprintln(r.stdout, "Everything was uploaded. Your Pi does the rest; see the job page.")
		removeJobDir(dir)
		return nil
	}
	switch cause := context.Cause(ctx); {
	case errors.Is(cause, errJobNotActive):
		removeJobDir(dir)
		return errJobNotActive
	case cause != nil:
		return fmt.Errorf("%w; %s", cause, startAgain)
	}
	// A pipeline that never ran leaves the test as it was, to be continued.
	var notStarted *notStartedError
	if errors.As(runErr, &notStarted) {
		return fmt.Errorf("%w; then %s", runErr, startAgain)
	}
	// The pipeline reported a problem or died, so the test cannot finish.
	reason := ""
	switch {
	case runErr != nil:
		reason = runErr.Error()
	case sent.inputsTooLarge:
		reason = "the prepared test images are larger than the server allows"
	case sent.failed == nil:
		reason = "the pipeline ended without all results"
	default:
		return fmt.Errorf("not everything could be uploaded (%v); %s", sent.failed, startAgain)
	}
	if err := r.api.fail(context.Background(), reason); err != nil && !errors.Is(err, errJobNotActive) {
		return fmt.Errorf("%s (the server could not be told: %v); %s", reason, err, startAgain)
	}
	removeJobDir(dir)
	return fmt.Errorf("this test failed: %s", reason)
}

func (r *scanRun) updater() updater {
	return updater{installation: r.deps.installation, stdout: r.stdout, stderr: r.stderr}
}

// continueIn runs the scan again with another agent, and ends with its result.
// flags are the arguments before the link.
func (r *scanRun) continueIn(agent string, flags []string) (int, error) {
	// A second launch may have saved a newer token than this link's, and the
	// other agent forgets saved ones, so its link has to carry it.
	token := r.link.token
	if data, err := os.ReadFile(r.tokenFile()); err == nil && scanTokenPattern.Match(data) {
		token = string(data)
	}
	link := "edgemason-agent://scan?job=" + strconv.FormatInt(r.link.jobID, 10) + "&token=" + token
	code, err := r.updater().runAgent(agent, append(append([]string{"scan"}, flags...), link))
	if err != nil {
		r.tell("EdgeMason could not start %s: %v", agent, err)
		return 1, nil
	}
	return code, nil
}

// workDone reports whether this test has results already. They all have to come
// from one version of the agent, so such a test is never updated.
func (r *scanRun) workDone() bool {
	return r.uploadedSomething() || r.state != nil && r.state.hasResults()
}

// startedVersions are the agent versions of the unfinished tests on this
// computer.
func (r *scanRun) startedVersions() []string {
	var versions []string
	jobs := filepath.Join(r.deps.dataDir, "jobs")
	entries, _ := os.ReadDir(jobs)
	for _, entry := range entries {
		if state, err := loadState(filepath.Join(jobs, entry.Name())); err == nil && state != nil {
			versions = append(versions, state.AgentVersion)
		}
	}
	return versions
}

// updateFailed tells the user without holding up the test.
func (r *scanRun) updateFailed(cause error) {
	text := "EdgeMason could not update itself, so this test runs on version " + doctor.AgentVersion + "."
	fmt.Fprintf(r.stderr, "%s\nThe reason: %v\n", text, cause)
	if r.attended() {
		r.windows.Add(1)
		go func() {
			defer r.windows.Done()
			r.deps.dialogs.show(windowTitle, text)
		}()
	}
}
