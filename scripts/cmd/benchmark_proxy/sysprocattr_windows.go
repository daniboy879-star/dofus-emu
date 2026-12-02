//go:build windows

package main

import (
	"os/exec"
	"syscall"
)

// setSysProcAttr applies Windows-only process creation flags.
// CREATE_NO_WINDOW (0x08000000) prevents a console window from flashing
// when the proxy subprocess is launched. CreationFlags does not exist on
// non-Windows platforms, so this is gated behind the windows build tag.
func setSysProcAttr(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000}
}
