// DofusFarm addition to the pinned Photino.NET v4.0.16 managed sources.
using System.Runtime.InteropServices;

namespace Photino.NET;

public partial class PhotinoWindow
{
    [DllImport(DLL_NAME, CallingConvention = CallingConvention.Cdecl)]
    private static extern void Photino_Restore(IntPtr instance);

    /// <summary>
    /// Ask the native window manager to present this initialized window.
    /// On Linux, Photino.Native 4.0.22 implements this with gtk_window_present.
    /// </summary>
    public PhotinoWindow Restore()
    {
        if (_nativeInstance == IntPtr.Zero)
            throw new InvalidOperationException("The window must be created before it can be presented.");
        Invoke(() => Photino_Restore(_nativeInstance));
        return this;
    }
}
