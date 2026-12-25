package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime/multipart"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

var (
	errJobNotActive = errors.New("this test has already finished or was cancelled")
	errBadToken     = errors.New("this link no longer works")
	errTooLarge     = errors.New("the file is larger than the server allows")
)

// Requests without a file are small, so they get a plain time limit.
const scanRequestTimeout = 30 * time.Second

// newScanHTTPClient has no total time limit, because a model can take very long
// to upload. It limits connecting and the answer; upload limits stalls.
func newScanHTTPClient() *http.Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.DialContext = (&net.Dialer{Timeout: 30 * time.Second, KeepAlive: 30 * time.Second}).DialContext
	transport.TLSHandshakeTimeout = 30 * time.Second
	transport.ResponseHeaderTimeout = 5 * time.Minute
	// A repeated upload is answered before the file is sent.
	transport.ExpectContinueTimeout = 10 * time.Second
	return &http.Client{Transport: transport}
}

type scanJob struct {
	AccountEmail   string   `json:"account_email"`
	DeviceName     string   `json:"device_name"`
	PreprocessMode string   `json:"preprocess_mode"`
	RAMAvailableMB *float64 `json:"ram_available_mb"`
	MaxModelBytes  int64    `json:"max_model_bytes"`
	MaxInputsBytes int64    `json:"max_inputs_bytes"`
	InputsUploaded bool     `json:"inputs_uploaded"`
	Candidates     []struct {
		Recipe   string `json:"recipe"`
		Status   string `json:"status"`
		Uploaded bool   `json:"uploaded"`
	} `json:"candidates"`
}

// scanAPI speaks to the agent endpoints of one job.
type scanAPI struct {
	client *http.Client
	url    string // .../api/v1/agent/jobs/{id}
	token  string
	stall  time.Duration // an upload that moves nothing for this long is given up
}

func (a *scanAPI) job(ctx context.Context) (scanJob, error) {
	var job scanJob
	ctx, cancel := context.WithTimeout(ctx, scanRequestTimeout)
	defer cancel()
	err := a.do(ctx, http.MethodGet, "", nil, &job)
	return job, err
}

func (a *scanAPI) post(ctx context.Context, path string, body map[string]string) error {
	data, err := json.Marshal(body)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(ctx, scanRequestTimeout)
	defer cancel()
	return a.do(ctx, http.MethodPost, path, bytes.NewReader(data), nil)
}

func (a *scanAPI) progress(ctx context.Context, step, recipe string) error {
	body := map[string]string{"step": step}
	if recipe != "" {
		body["recipe"] = recipe
	}
	return a.post(ctx, "/progress", body)
}

func (a *scanAPI) outcome(ctx context.Context, recipe, status, reason string) error {
	if reason == "" {
		reason = status
	}
	return a.post(ctx, "/candidates/"+recipe+"/outcome", map[string]string{"status": status, "reason": reason})
}

func (a *scanAPI) fail(ctx context.Context, reason string) error {
	if reason == "" {
		reason = "the computer could not prepare the models"
	}
	if runes := []rune(reason); len(runes) > 500 {
		reason = string(runes[:500])
	}
	return a.post(ctx, "/fail", map[string]string{"reason": reason})
}

func (a *scanAPI) request(ctx context.Context, method, path string, body io.Reader) (*http.Request, error) {
	req, err := http.NewRequestWithContext(ctx, method, a.url+path, body)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+a.token)
	return req, nil
}

func (a *scanAPI) do(ctx context.Context, method, path string, body io.Reader, out any) error {
	req, err := a.request(ctx, method, path, body)
	if err != nil {
		return err
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	return a.send(req, out)
}

func (a *scanAPI) send(req *http.Request, out any) error {
	resp, err := a.client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 200 && resp.StatusCode < 300 {
		if out == nil {
			_, _ = io.Copy(io.Discard, resp.Body)
			return nil
		}
		return json.NewDecoder(resp.Body).Decode(out)
	}
	var problem struct {
		Error   string `json:"error"`
		Message string `json:"message"`
	}
	_ = json.NewDecoder(io.LimitReader(resp.Body, 1<<16)).Decode(&problem)
	switch {
	case resp.StatusCode == http.StatusUnauthorized:
		return errBadToken
	case resp.StatusCode == http.StatusConflict && problem.Error == "job_not_active":
		return errJobNotActive
	case resp.StatusCode == http.StatusRequestEntityTooLarge:
		return errTooLarge
	}
	return fmt.Errorf("the server answered %d %s", resp.StatusCode, problem.Message)
}

// upload sends a file as the multipart field "file", with its length known in
// advance, which the server requires.
func (a *scanAPI) upload(ctx context.Context, path, file string, fields map[string]string) error {
	f, err := os.Open(file)
	if err != nil {
		return err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return err
	}

	var head bytes.Buffer
	form := multipart.NewWriter(&head)
	for name, value := range fields {
		if err := form.WriteField(name, value); err != nil {
			return err
		}
	}
	if _, err := form.CreateFormFile("file", filepath.Base(file)); err != nil {
		return err
	}
	headLen := head.Len()
	if err := form.Close(); err != nil {
		return err
	}
	start, end := head.Bytes()[:headLen], head.Bytes()[headLen:]

	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	body := &stallReader{
		r:     io.MultiReader(bytes.NewReader(start), f, bytes.NewReader(end)),
		limit: a.stall,
		timer: time.AfterFunc(a.stall, cancel),
	}
	defer body.timer.Stop()

	req, err := a.request(ctx, http.MethodPut, path, body)
	if err != nil {
		return err
	}
	req.ContentLength = int64(len(start)) + info.Size() + int64(len(end))
	req.Header.Set("Content-Type", form.FormDataContentType())
	req.Header.Set("Expect", "100-continue")
	return a.send(req, nil)
}

// stallReader restarts the timer each time the connection takes more of the file.
type stallReader struct {
	r     io.Reader
	limit time.Duration
	timer *time.Timer
}

func (s *stallReader) Read(p []byte) (int, error) {
	n, err := s.r.Read(p)
	if err != nil {
		s.timer.Stop() // all sent; the answer has its own limit
	} else {
		s.timer.Reset(s.limit)
	}
	return n, err
}
