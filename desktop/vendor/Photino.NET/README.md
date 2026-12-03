# Pinned Linux Photino wrapper

The Linux host builds these managed sources from
[Photino.NET v4.0.16](https://github.com/tryphotino/photino.NET/tree/v4.0.16/Photino.NET).
The Windows host continues to use the unmodified Photino.NET 4.0.16 NuGet package.

The original wrapper has no managed activation method. Its existing native
dependency already exports
[Photino_Restore](https://github.com/tryphotino/photino.Native/blob/v4.0.22/Photino.Native/Exports.cpp#L184-L187),
whose Linux implementation calls
[gtk_window_present](https://github.com/tryphotino/photino.Native/blob/v4.0.22/Photino.Native/Photino.Linux.cpp#L509-L512).
`PhotinoWindow.Activation.cs` exposes that operation through the window's own
`Invoke` method and native instance. It does not discover windows by title or
read private fields with reflection. Native binaries are still supplied by the
unchanged Photino.Native 4.0.22 package. No native rebuild is required.

`PhotinoWindow.Hosted.cs` supplies native creation without entering
`WaitForClose`'s singleton loop. `desktop/Linux/PhotinoUiLoop.cs` owns one GTK
thread and posts window work through GLib. The same thread creates every client
and continues pumping after an individual root window calls `gtk_main_quit`.
Readiness begins at `WindowCreated` and ends at the actual close transition.

The seven upstream C# files are unchanged. Their Git blob identifiers are:

| File | Upstream Git blob |
| --- | --- |
| PhotinoDialogEnums.cs | 32967bb71e0d135d0f91c62ecab9f5b846c10fb7 |
| PhotinoDllImports.cs | 645acefc723277af66c615f4dafe899dbf530871 |
| PhotinoMonitorStruct.cs | a5873fd3f443e5fab3b6cf84deb5f9dd55691803 |
| PhotinoNativeDelegates.cs | ddab55db92366bec41e96c90d954d78e472d5ea7 |
| PhotinoNativeParameters.cs | cd138b622bdde8da6702df093dc2c791e2ba0ed3 |
| PhotinoNetDelegates.cs | 098fa9e660c7463cd7fed0ba8eef68e5c6190ad3 |
| PhotinoWindow.NET.cs | 1f7e9ae421838685227b124472540024a9d69727 |

The full Apache 2.0 license is preserved in `LICENSE`; `NOTICE` records provenance
and local additions. When upgrading Photino, compare the new managed and native
APIs, remove this extension if upstream supplies activation, and run the Linux
host tests plus the native two-window activation smoke test.
