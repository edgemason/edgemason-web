package main

var allRecipes = []string{"fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"}

type fakeDialogs struct {
	confirmed []bool   // answers, in order; none left means No
	files     []string // chosen in order; none left means the window is closed
	asked     []string // confirm texts
	titles    []string // file window titles
	shown     []string // messages
}

func (d *fakeDialogs) confirm(title, text string) bool {
	d.asked = append(d.asked, text)
	if len(d.confirmed) == 0 {
		return false
	}
	answer := d.confirmed[0]
	d.confirmed = d.confirmed[1:]
	return answer
}

func (d *fakeDialogs) chooseFile(title string, _ fileKind) (string, error) {
	d.titles = append(d.titles, title)
	if len(d.files) == 0 {
		return "", errDialogCanceled
	}
	file := d.files[0]
	d.files = d.files[1:]
	return file, nil
}

func (d *fakeDialogs) show(title, text string) { d.shown = append(d.shown, text) }
