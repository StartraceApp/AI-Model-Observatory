// This small local launcher has no Python dependency for the official fallback.
// Installed per user only after explicit consent. Keep command arguments and
// protocol handles unchanged. Never intercept application data in this process.
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

internal static class StartraceDesktop
{
    // Replaced with the current installation's absolute interpreter at build time.
    const string Observer = @"__STARTRACE_INTERPRETER__";
    const string Family = "OpenAI.Codex_2p2nqsd0c76g0";

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern int GetPackagesByPackageFamily(
        string family, ref uint count, [Out] IntPtr[] names, ref uint length, IntPtr data);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern int GetPackagePathByFullName(
        string name, ref uint size, StringBuilder path);

    static string Official()
    {
        // Resolve at every launch. An MSIX upgrade may change the package path.
        uint count = 0, chars = 0;
        if (GetPackagesByPackageFamily(Family, ref count, null, ref chars, IntPtr.Zero) != 122 ||
            count == 0 || count > 256 || chars == 0 || chars > 65536)
            return null;
        IntPtr[] names = new IntPtr[count];
        IntPtr memory = Marshal.AllocHGlobal((int)chars * 2);
        try
        {
            if (GetPackagesByPackageFamily(Family, ref count, names, ref chars, memory) != 0)
                return null;
            Version best = new Version(0, 0);
            string selected = null;
            for (int i = 0; i < count; ++i)
            {
                string name = Marshal.PtrToStringUni(names[i]);
                string[] parts = name.Split('_');
                Version version;
                if (parts.Length < 5 || parts[0] != "OpenAI.Codex" ||
                    !Version.TryParse(parts[1], out version) || version < best)
                    continue;
                uint size = 0;
                if (GetPackagePathByFullName(name, ref size, null) != 122 ||
                    size == 0 || size > 32768)
                    continue;
                StringBuilder folder = new StringBuilder((int)size);
                if (GetPackagePathByFullName(name, ref size, folder) != 0)
                    continue;
                string resources = Path.Combine(folder.ToString(), @"app\resources");
                string cli = Path.Combine(resources, "codex.exe");
                if (!File.Exists(Path.Combine(resources, "app.asar")) || !File.Exists(cli))
                    continue;
                best = version;
                selected = cli;
            }
            return selected;
        }
        finally { Marshal.FreeHGlobal(memory); }
    }

    static ProcessStartInfo Child(string file, string args)
    {
        var info = new ProcessStartInfo(file, args);
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        // Make .NET pass the inherited stdin/stdout handles even without a
        // console. The application protocol stays entirely outside this process.
        info.RedirectStandardError = true;
        info.EnvironmentVariables.Remove("CODEX_CLI_PATH");
        info.EnvironmentVariables.Remove("AMO_RECEIPT_CLI");
        info.EnvironmentVariables.Remove("AMO_RECEIPT_LAUNCH");
        return info;
    }

    static string Arguments()
    {
        // The executable path is the only token we replace. Retain the original
        // spelling and quoting of all flags, including nested -c JSON strings.
        string line = Environment.CommandLine;
        bool quoted = false;
        for (int i = 0; i < line.Length; ++i)
        {
            if (line[i] == '"') quoted = !quoted;
            if (!quoted && (line[i] == ' ' || line[i] == '\t'))
                return line.Substring(i + 1);
        }
        return "";
    }

    static int? Observe(string cli, string args)
    {
        // The Python bridge signals only after starting the actual server.
        // A missing project or an unavailable monitor must leave Codex usable.
        if (!File.Exists(Observer)) return null;
        string nonce = Guid.NewGuid().ToString("N");
        using (var launched = new EventWaitHandle(false, EventResetMode.ManualReset,
                                                 @"Local\AMOReceipt-" + nonce))
        {
            var info = Child(Observer, "-I -B -X utf8 -m amo.receipt_bridge --desktop " + args);
            info.EnvironmentVariables["AMO_RECEIPT_CLI"] = cli;
            info.EnvironmentVariables["AMO_RECEIPT_LAUNCH"] = nonce;
            using (var process = Process.Start(info))
            {
                // Suppress Python startup errors; none of them belong on stdio.
                process.StandardError.BaseStream.CopyTo(Stream.Null);
                process.WaitForExit();
                if (launched.WaitOne(0) || process.ExitCode == 0) return process.ExitCode;
                return null;
            }
        }
    }

    static int Main(string[] argv)
    {
        string cli = Official();
        if (cli == null) return 2;
        string args = Arguments();
        if (Array.IndexOf(argv, "app-server") >= 0 &&
            Array.IndexOf(argv, "--analytics-default-enabled") >= 0 &&
            File.Exists(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "enabled")))
        {
            try
            {
                int? code = Observe(cli, args);
                if (code.HasValue) return code.Value;
            }
            catch (System.ComponentModel.Win32Exception) { }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
        using (var process = Process.Start(Child(cli, args)))
        {
            process.StandardError.BaseStream.CopyTo(Console.OpenStandardError());
            process.WaitForExit();
            return process.ExitCode;
        }
    }
}
