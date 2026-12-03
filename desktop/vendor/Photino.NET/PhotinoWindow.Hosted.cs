// DofusFarm addition to the pinned Photino.NET v4.0.16 managed sources.
namespace Photino.NET;

public partial class PhotinoWindow
{
    /// <summary>
    /// Create a Linux window on the calling GTK owner thread without taking
    /// ownership of the application's main loop. The host must already run GTK.
    /// </summary>
    public PhotinoWindow CreateWindow()
    {
        if (!IsLinuxPlatform)
            throw new PlatformNotSupportedException("Hosted window creation is used by the Linux GTK host.");
        if (Environment.CurrentManagedThreadId != _managedThreadId)
            throw new InvalidOperationException("Create the Photino object and native window on the GTK owner thread.");
        if (_nativeInstance != IntPtr.Zero)
            throw new InvalidOperationException("The native window has already been created.");

        // Same initialization as v4.0.16 WaitForClose; deliberately omit its
        // static singleton-loop flag and Photino_WaitForExit call. The host owns
        // one persistent GTK loop for every client, including later restarts.
        int index = 0;
        foreach (var scheme in CustomSchemes.Take(16))
            _startupParameters.CustomSchemeNames[index++] = scheme.Key;
        _startupParameters.NativeParent = _dotNetParent == null ? IntPtr.Zero : _dotNetParent._nativeInstance;

        var errors = _startupParameters.GetParamErrors();
        if (errors.Count != 0)
            throw new ArgumentException("Invalid Photino startup parameters: " + string.Join("\n", errors));

        OnWindowCreating();
        _nativeInstance = Photino_ctor(ref _startupParameters);
        if (_nativeInstance == IntPtr.Zero)
            throw new InvalidOperationException("Photino did not create a native window.");
        OnWindowCreated();
        return this;
    }
}
