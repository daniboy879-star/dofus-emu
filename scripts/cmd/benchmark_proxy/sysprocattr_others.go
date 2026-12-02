//go:build !windows

package main

import "os/exec"

// setSysProcAttr is a no-op on non-Windows platforms. CreationFlags is a
// Windows-only field of syscall.SysProcAttr and does not exist on Linux.
func setSysProcAttr(cmd *exec.Cmd) {
	// Nothing to configure on non-Windows platforms.
}
