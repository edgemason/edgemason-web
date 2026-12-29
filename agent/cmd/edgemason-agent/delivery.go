package main

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"sync"
	"time"
)

const uploadRetries = 5

// deliveryTarget is where results go and where what arrived is recorded.
type deliveryTarget struct {
	api            *scanAPI
	state          *scanState
	retryWait      time.Duration // before the first retry of an upload
	inputsUploaded bool          // the server already has the test images
}

// delivery sends results one at a time, beside the pipeline.
type delivery struct {
	to     deliveryTarget
	ctx    context.Context
	stopOn func(error) // ends the scan if the error means nothing more can be sent
	tasks  chan func()
	wg     sync.WaitGroup

	mu sync.Mutex
	// What the server still needs; an entry goes once it has confirmed it.
	missing map[string]bool
	// What the server has not confirmed, for the last pass.
	unsent []unsent
	failed error // why the last attempt at one of them failed

	queued         bool // the test images are on their way or already there
	inputsTooLarge bool
}

type unsent struct {
	name      string // a recipe, or "inputs"
	tried     bool   // false while held back for the test images
	send      func() error
	confirmed func() // records in the state that the server has it
}

func startDelivery(ctx context.Context, to deliveryTarget, missing map[string]bool, stopOn func(error)) *delivery {
	d := &delivery{
		to: to, ctx: ctx, stopOn: stopOn, tasks: make(chan func(), 16),
		missing: missing, queued: to.inputsUploaded,
	}
	d.wg.Add(1)
	go func() {
		defer d.wg.Done()
		for task := range d.tasks {
			task()
		}
	}()
	return d
}

// wants reports whether the server still needs this.
func (d *delivery) wants(name string) bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.missing[name]
}

// complete reports whether the server has confirmed everything.
func (d *delivery) complete() bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	return len(d.missing) == 0
}

// inputs queues the test images, once.
func (d *delivery) inputs(path string) {
	if d.queued {
		return
	}
	d.queued = true
	d.queue("inputs", func() error {
		err := d.to.api.upload(d.ctx, "/inputs", path, nil)
		d.inputsTooLarge = errors.Is(err, errTooLarge)
		return err
	}, func() { d.to.state.InputsUploaded = true })
}

// result queues what the driver reported for one candidate.
func (d *delivery) result(m driverMessage) {
	d.queue(m.Recipe, func() error { return d.sendCandidate(d.ctx, m) }, func() {
		done := d.to.state.Candidates[m.Recipe]
		done.Uploaded = true
		d.to.state.Candidates[m.Recipe] = done
	})
}

func (d *delivery) queue(name string, send func() error, confirmed func()) {
	d.tasks <- func() {
		d.attempt(unsent{name: name, send: send, confirmed: confirmed}, d.retrying)
	}
}

// attempt sends one result; upload makes the request. Nothing but the images is
// sent before the server has them.
func (d *delivery) attempt(u unsent, upload func(func() error) error) {
	if d.ctx.Err() != nil {
		return
	}
	err := errors.New("the test images are not uploaded yet")
	if u.name == "inputs" || !d.wants("inputs") {
		u.tried = true
		err = upload(u.send)
	}
	d.stopOn(err)
	if err == nil {
		err = d.to.state.update(u.confirmed)
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	if err != nil {
		d.failed = fmt.Errorf("%s: %w", u.name, err)
		d.unsent = append(d.unsent, u)
	} else {
		delete(d.missing, u.name)
	}
}

// retrying makes an upload again after network trouble, waiting longer each time.
func (d *delivery) retrying(send func() error) error {
	err := send()
	for wait, tries := d.to.retryWait, 0; tries < uploadRetries && worthRetrying(err); wait, tries = 2*wait, tries+1 {
		select {
		case <-d.ctx.Done():
			return err
		case <-time.After(wait):
		}
		err = send()
	}
	return err
}

// finish waits for what is queued. With lastPass, everything still missing then
// gets one more try, the images first; what was held back for them gets its
// first one, with every retry.
func (d *delivery) finish(lastPass bool) {
	close(d.tasks)
	d.wg.Wait()
	if !lastPass {
		return
	}
	last := d.unsent
	d.unsent, d.failed = nil, nil
	order := func(u unsent) int {
		if u.name == "inputs" {
			return 0
		}
		return 1
	}
	slices.SortStableFunc(last, func(a, b unsent) int { return cmp.Compare(order(a), order(b)) })
	for _, u := range last {
		upload := d.retrying
		if u.tried {
			upload = func(send func() error) error { return send() }
		}
		d.attempt(u, upload)
	}
}

func (d *delivery) sendCandidate(ctx context.Context, m driverMessage) error {
	if m.Status != "built" {
		return d.to.api.outcome(ctx, m.Recipe, m.Status, m.Reason)
	}
	number := func(v float64) string { return strconv.FormatFloat(v, 'g', -1, 64) }
	fields := map[string]string{"accuracy": number(m.Accuracy), "accuracy_drop": number(m.AccuracyDrop)}
	if m.AccuracyTop5 != nil {
		fields["accuracy_top5"] = number(*m.AccuracyTop5)
	}
	err := d.to.api.upload(ctx, "/candidates/"+m.Recipe, m.Path, fields)
	if errors.Is(err, errTooLarge) { // it never will be accepted
		return d.to.api.outcome(ctx, m.Recipe, "failed", errTooLarge.Error())
	}
	return err
}
