[CmdletBinding()]
param(
    [Parameter(DontShow = $true)]
    [ValidateSet('None', 'PostMovePreJournal', 'Rollback', 'PostCommitCleanup', 'PartialCleanup', 'OwnerCleanup', 'RootCleanup', 'UnexpectedOperationState')]
    [string]$InstallerTestFailurePoint = 'None',
    [Parameter(DontShow = $true)]
    [string]$InstallerTestArchivePath = ''
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$Version = '0.19.1'
$ExpectedArchiveSha256 = 'da948ad707ed690426473aaba2046cd61f8f90f6f0e7dab6be0d5796531de67d'
$ExpectedExecutableSha256 = 'b0dd1fd21eea5d8fe1325f55f7118213c21f36de8a261e04c0624a5ab9fd7830'
$AssetName = "restic_${Version}_windows_amd64.zip"
$ExtractedName = "restic_${Version}_windows_amd64.exe"
$Uri = 'https://github.com/restic/restic/releases/download/v0.19.1/restic_0.19.1_windows_amd64.zip'
$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$ResticParent = [IO.Path]::GetFullPath((Join-Path $ProjectRoot '.runtime/tools/restic'))
$Target = [IO.Path]::GetFullPath((Join-Path $ResticParent $Version))

if (-not ('ResticInstallerNativeAnchor' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

public sealed class ResticInstallerProcessResult {
    public int ExitCode { get; internal set; }
    public string Stdout { get; internal set; }
    public string Stderr { get; internal set; }
    public bool TimedOut { get; internal set; }
    public bool OutputTruncated { get; internal set; }
}

public static class ResticInstallerProcessRunner {
    public static bool InjectProcessKillFailure = false;
    [StructLayout(LayoutKind.Sequential)]
    private struct SECURITY_ATTRIBUTES {
        public int Length; public IntPtr SecurityDescriptor;
        [MarshalAs(UnmanagedType.Bool)] public bool InheritHandle;
    }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFO {
        public int Size; public string Reserved; public string Desktop; public string Title;
        public int X; public int Y; public int XSize; public int YSize;
        public int XCountChars; public int YCountChars; public int FillAttribute;
        public int Flags; public short ShowWindow; public short ReservedBytes;
        public IntPtr ReservedPointer; public IntPtr StandardInput;
        public IntPtr StandardOutput; public IntPtr StandardError;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_INFORMATION {
        public IntPtr Process; public IntPtr Thread; public uint ProcessId; public uint ThreadId;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION {
        public long PerProcessUserTimeLimit; public long PerJobUserTimeLimit; public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize; public UIntPtr MaximumWorkingSetSize; public uint ActiveProcessLimit;
        public UIntPtr Affinity; public uint PriorityClass; public uint SchedulingClass;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct IO_COUNTERS {
        public ulong ReadOperationCount; public ulong WriteOperationCount; public ulong OtherOperationCount;
        public ulong ReadTransferCount; public ulong WriteTransferCount; public ulong OtherTransferCount;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation; public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit; public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed; public UIntPtr PeakJobMemoryUsed;
    }
    private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000;
    private const uint CREATE_SUSPENDED = 0x00000004;
    private const uint CREATE_NO_WINDOW = 0x08000000;
    private const uint CREATE_UNICODE_ENVIRONMENT = 0x00000400;
    private const int STARTF_USESTDHANDLES = 0x00000100;
    private const uint HANDLE_FLAG_INHERIT = 0x00000001;
    private const uint WAIT_OBJECT_0 = 0;
    private const uint WAIT_TIMEOUT = 258;
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateJobObject(IntPtr securityAttributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(IntPtr job, int informationClass,
        IntPtr information, uint informationLength);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool TerminateJobObject(IntPtr job, uint exitCode);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CreatePipe(out IntPtr readPipe, out IntPtr writePipe,
        ref SECURITY_ATTRIBUTES attributes, uint size);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetHandleInformation(IntPtr handle, uint mask, uint flags);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CreateProcessW(string applicationName, StringBuilder commandLine,
        IntPtr processAttributes, IntPtr threadAttributes, bool inheritHandles,
        uint creationFlags, IntPtr environment, string currentDirectory,
        ref STARTUPINFO startupInfo, out PROCESS_INFORMATION processInformation);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint ResumeThread(IntPtr thread);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetExitCodeProcess(IntPtr process, out uint exitCode);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool TerminateProcess(IntPtr process, uint exitCode);
    private sealed class DrainState {
        public StreamReader Reader;
        public int Limit;
        public StringBuilder Buffer = new StringBuilder();
        public ManualResetEvent Overflow;
        public Exception Error;
    }

    private static void Drain(object stateObject) {
        var state = (DrainState)stateObject;
        var chunk = new char[512];
        try {
            while (true) {
                int count = state.Reader.Read(chunk, 0, chunk.Length);
                if (count == 0) return;
                int remaining = state.Limit - state.Buffer.Length;
                if (remaining > 0) state.Buffer.Append(chunk, 0, Math.Min(remaining, count));
                if (count > remaining) state.Overflow.Set();
            }
        }
        catch (Exception error) { state.Error = error; }
    }

    private static bool IsSignaled(IntPtr process) {
        return process != IntPtr.Zero && WaitForSingleObject(process, 0) == WAIT_OBJECT_0;
    }

    private static IntPtr CreateKillOnCloseJob() {
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        if (job == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error(), "job creation failed");
        IntPtr buffer = IntPtr.Zero;
        try {
            var limits = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            int size = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
            buffer = Marshal.AllocHGlobal(size);
            Marshal.StructureToPtr(limits, buffer, false);
            if (!SetInformationJobObject(job, 9, buffer, (uint)size)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "job configuration failed");
            }
            return job;
        }
        catch { CloseHandle(job); throw; }
        finally { if (buffer != IntPtr.Zero) Marshal.FreeHGlobal(buffer); }
    }

    private static void TerminateAndReap(IntPtr processHandle, IntPtr job, List<string> diagnostics) {
        if (processHandle == IntPtr.Zero || IsSignaled(processHandle)) return;
        if (job != IntPtr.Zero) {
            try { if (!TerminateJobObject(job, 1)) diagnostics.Add("job termination failed: Win32"); }
            catch (Exception jobError) { diagnostics.Add("job termination failed: " + jobError.GetType().Name); }
        }
        if (WaitForSingleObject(processHandle, 250) != WAIT_OBJECT_0) {
            try {
                if (InjectProcessKillFailure) throw new InvalidOperationException("injected process kill failure");
                if (!TerminateProcess(processHandle, 1)) diagnostics.Add("process termination failed: Win32");
            }
            catch (Exception killError) { diagnostics.Add("process termination failed: " + killError.GetType().Name); }
        }
        try {
            if (WaitForSingleObject(processHandle, 1000) != WAIT_OBJECT_0) diagnostics.Add("process reap timed out");
        }
        catch (Exception waitError) { diagnostics.Add("process reap failed: " + waitError.GetType().Name); }
    }

    private static void CloseNativeHandle(ref IntPtr handle, string label, List<string> diagnostics) {
        if (handle == IntPtr.Zero) return;
        try { if (!CloseHandle(handle)) diagnostics.Add(label + " close failed: Win32"); }
        catch (Exception error) { diagnostics.Add(label + " close failed: " + error.GetType().Name); }
        handle = IntPtr.Zero;
    }

    private static void CreateRedirectPipe(out IntPtr parentEnd, out IntPtr childEnd, bool childWrites) {
        var attributes = new SECURITY_ATTRIBUTES {
            Length = Marshal.SizeOf(typeof(SECURITY_ATTRIBUTES)),
            SecurityDescriptor = IntPtr.Zero, InheritHandle = true
        };
        IntPtr readPipe, writePipe;
        if (!CreatePipe(out readPipe, out writePipe, ref attributes, 0)) {
            throw new Win32Exception(Marshal.GetLastWin32Error(), "redirect pipe creation failed");
        }
        parentEnd = childWrites ? readPipe : writePipe;
        childEnd = childWrites ? writePipe : readPipe;
        if (!SetHandleInformation(parentEnd, HANDLE_FLAG_INHERIT, 0)) {
            int error = Marshal.GetLastWin32Error();
            CloseHandle(readPipe); CloseHandle(writePipe);
            parentEnd = IntPtr.Zero; childEnd = IntPtr.Zero;
            throw new Win32Exception(error, "redirect pipe ownership failed");
        }
    }

    private static string QuoteArgument(string value) {
        if (value == null) throw new ArgumentNullException("value");
        if (value.Length != 0 && value.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0) return value;
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char character in value) {
            if (character == '\\') { slashes++; continue; }
            if (character == '"') {
                result.Append('\\', slashes * 2 + 1); result.Append('"'); slashes = 0; continue;
            }
            if (slashes != 0) { result.Append('\\', slashes); slashes = 0; }
            result.Append(character);
        }
        if (slashes != 0) result.Append('\\', slashes * 2);
        result.Append('"');
        return result.ToString();
    }

    private static StringBuilder BuildCommandLine(ProcessStartInfo startInfo) {
        if (!String.IsNullOrEmpty(startInfo.Arguments)) {
            throw new InvalidOperationException("raw process argument strings are forbidden");
        }
        var command = new StringBuilder(QuoteArgument(startInfo.FileName));
        foreach (string argument in startInfo.ArgumentList) command.Append(' ').Append(QuoteArgument(argument));
        return command;
    }

    private static IntPtr BuildEnvironment(ProcessStartInfo startInfo) {
        var entries = new List<KeyValuePair<string, string>>();
        foreach (KeyValuePair<string, string> entry in startInfo.Environment) {
            if (String.IsNullOrEmpty(entry.Key) || entry.Key.IndexOf('=') >= 0 || entry.Value == null) {
                throw new InvalidOperationException("process environment is invalid");
            }
            entries.Add(entry);
        }
        entries.Sort((left, right) => StringComparer.OrdinalIgnoreCase.Compare(left.Key, right.Key));
        var block = new StringBuilder();
        foreach (var entry in entries) block.Append(entry.Key).Append('=').Append(entry.Value).Append('\0');
        block.Append('\0');
        if (entries.Count == 0) block.Append('\0');
        return Marshal.StringToHGlobalUni(block.ToString());
    }

    private static StreamReader CreatePipeReader(ref IntPtr rawHandle, string label) {
        if (rawHandle == IntPtr.Zero) throw new InvalidOperationException(label + " pipe handle is missing");
        SafeFileHandle safeHandle = null;
        FileStream fileStream = null;
        try {
            safeHandle = new SafeFileHandle(rawHandle, true);
            rawHandle = IntPtr.Zero;
            fileStream = new FileStream(safeHandle, FileAccess.Read, 4096, false);
            safeHandle = null;
            var reader = new StreamReader(fileStream, Encoding.UTF8, true, 1024, false);
            fileStream = null;
            return reader;
        }
        finally {
            if (fileStream != null) fileStream.Dispose();
            if (safeHandle != null) safeHandle.Dispose();
        }
    }

    public static ResticInstallerProcessResult Run(ProcessStartInfo startInfo, int timeoutMilliseconds, int outputLimit) {
        if (timeoutMilliseconds <= 0 || outputLimit <= 0) throw new ArgumentOutOfRangeException();
        if (startInfo == null || String.IsNullOrWhiteSpace(startInfo.FileName) || startInfo.UseShellExecute ||
            !startInfo.RedirectStandardOutput || !startInfo.RedirectStandardError) {
            throw new InvalidOperationException("restic process start contract is invalid");
        }
        var overflow = new ManualResetEvent(false);
        DrainState stdout = null, stderr = null;
        Thread stdoutThread = null, stderrThread = null;
        var diagnostics = new List<string>();
        Exception primary = null;
        bool timedOut = false;
        bool truncated = false;
        int exitCode = -1;
        IntPtr job = IntPtr.Zero;
        IntPtr environment = IntPtr.Zero;
        IntPtr stdoutRead = IntPtr.Zero, stdoutWrite = IntPtr.Zero;
        IntPtr stderrRead = IntPtr.Zero, stderrWrite = IntPtr.Zero;
        IntPtr stdinWrite = IntPtr.Zero, stdinRead = IntPtr.Zero;
        IntPtr processHandle = IntPtr.Zero, threadHandle = IntPtr.Zero;
        StreamReader stdoutReader = null, stderrReader = null;
        try {
            job = CreateKillOnCloseJob();
            CreateRedirectPipe(out stdoutRead, out stdoutWrite, true);
            CreateRedirectPipe(out stderrRead, out stderrWrite, true);
            CreateRedirectPipe(out stdinWrite, out stdinRead, false);
            environment = BuildEnvironment(startInfo);
            var startup = new STARTUPINFO {
                Size = Marshal.SizeOf(typeof(STARTUPINFO)), Flags = STARTF_USESTDHANDLES,
                StandardInput = stdinRead, StandardOutput = stdoutWrite, StandardError = stderrWrite
            };
            PROCESS_INFORMATION processInformation;
            uint creationFlags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT |
                (startInfo.CreateNoWindow ? CREATE_NO_WINDOW : 0u);
            if (!CreateProcessW(startInfo.FileName, BuildCommandLine(startInfo), IntPtr.Zero, IntPtr.Zero,
                    true, creationFlags, environment,
                    String.IsNullOrWhiteSpace(startInfo.WorkingDirectory) ? null : startInfo.WorkingDirectory,
                    ref startup, out processInformation)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "restic version process did not start");
            }
            processHandle = processInformation.Process;
            threadHandle = processInformation.Thread;
            CloseNativeHandle(ref stdoutWrite, "child stdout", diagnostics);
            CloseNativeHandle(ref stderrWrite, "child stderr", diagnostics);
            CloseNativeHandle(ref stdinRead, "child stdin", diagnostics);
            CloseNativeHandle(ref stdinWrite, "parent stdin", diagnostics);
            if (!AssignProcessToJobObject(job, processHandle)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "job assignment failed");
            }
            stdoutReader = CreatePipeReader(ref stdoutRead, "stdout");
            stderrReader = CreatePipeReader(ref stderrRead, "stderr");
            stdout = new DrainState { Reader = stdoutReader, Limit = outputLimit, Overflow = overflow };
            stderr = new DrainState { Reader = stderrReader, Limit = outputLimit, Overflow = overflow };
            stdoutThread = new Thread(Drain) { IsBackground = true, Name = "restic-version-stdout" };
            stderrThread = new Thread(Drain) { IsBackground = true, Name = "restic-version-stderr" };
            stdoutThread.Start(stdout);
            stderrThread.Start(stderr);
            if (ResumeThread(threadHandle) == UInt32.MaxValue) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "contained process resume failed");
            }
            var timer = Stopwatch.StartNew();
            while (true) {
                if (overflow.WaitOne(0)) { truncated = true; break; }
                uint wait = WaitForSingleObject(processHandle, 25);
                if (wait == WAIT_OBJECT_0) break;
                if (wait != WAIT_TIMEOUT) throw new Win32Exception(Marshal.GetLastWin32Error(), "process wait failed");
                if (timer.ElapsedMilliseconds >= timeoutMilliseconds) { timedOut = true; break; }
            }
            if (timedOut || truncated) TerminateAndReap(processHandle, job, diagnostics);
        }
        catch (Exception error) { primary = error; }
        finally {
            TerminateAndReap(processHandle, job, diagnostics);
            if (job != IntPtr.Zero) {
                try { if (!CloseHandle(job)) diagnostics.Add("job close failed: Win32"); }
                catch (Exception error) { diagnostics.Add("job close failed: " + error.GetType().Name); }
                job = IntPtr.Zero;
            }
            try { if (stdoutReader != null) stdoutReader.Close(); }
            catch (Exception error) { diagnostics.Add("stdout close failed: " + error.GetType().Name); }
            try { if (stderrReader != null) stderrReader.Close(); }
            catch (Exception error) { diagnostics.Add("stderr close failed: " + error.GetType().Name); }
            try {
                if (stdoutThread != null && !stdoutThread.Join(1000)) diagnostics.Add("stdout reader join timed out");
            }
            catch (Exception error) { diagnostics.Add("stdout reader join failed: " + error.GetType().Name); }
            try {
                if (stderrThread != null && !stderrThread.Join(1000)) diagnostics.Add("stderr reader join timed out");
            }
            catch (Exception error) { diagnostics.Add("stderr reader join failed: " + error.GetType().Name); }
            if (stdout != null && stdout.Error != null) diagnostics.Add("stdout read failed: " + stdout.Error.GetType().Name);
            if (stderr != null && stderr.Error != null) diagnostics.Add("stderr read failed: " + stderr.Error.GetType().Name);
            if (processHandle != IntPtr.Zero && IsSignaled(processHandle)) {
                try {
                    uint nativeExitCode;
                    if (!GetExitCodeProcess(processHandle, out nativeExitCode)) diagnostics.Add("exit-code read failed: Win32");
                    else exitCode = unchecked((int)nativeExitCode);
                }
                catch (Exception error) { diagnostics.Add("exit-code read failed: " + error.GetType().Name); }
            }
            CloseNativeHandle(ref stdinWrite, "parent stdin", diagnostics);
            CloseNativeHandle(ref stdinRead, "child stdin", diagnostics);
            CloseNativeHandle(ref stdoutRead, "parent stdout", diagnostics);
            CloseNativeHandle(ref stdoutWrite, "child stdout", diagnostics);
            CloseNativeHandle(ref stderrRead, "parent stderr", diagnostics);
            CloseNativeHandle(ref stderrWrite, "child stderr", diagnostics);
            CloseNativeHandle(ref threadHandle, "process thread", diagnostics);
            CloseNativeHandle(ref processHandle, "process", diagnostics);
            if (environment != IntPtr.Zero) Marshal.FreeHGlobal(environment);
            overflow.Dispose();
        }
        if (primary != null) {
            string suffix = diagnostics.Count == 0 ? "" : "; teardown=" + String.Join(",", diagnostics.ToArray());
            throw new InvalidOperationException(primary.Message + suffix, primary);
        }
        if (diagnostics.Count != 0) throw new InvalidOperationException("restic version process teardown failed: " + String.Join(",", diagnostics.ToArray()));
        return new ResticInstallerProcessResult {
            ExitCode = exitCode,
            Stdout = stdout == null ? "" : stdout.Buffer.ToString(),
            Stderr = stderr == null ? "" : stderr.Buffer.ToString(),
            TimedOut = timedOut,
            OutputTruncated = truncated
        };
    }
}

public sealed class ResticInstallerNativeAnchor : IDisposable {
    [StructLayout(LayoutKind.Sequential)]
    private struct FILETIME { public uint Low; public uint High; }
    [StructLayout(LayoutKind.Sequential)]
    private struct BY_HANDLE_FILE_INFORMATION {
        public uint Attributes; public FILETIME Creation; public FILETIME Access; public FILETIME Write;
        public uint Volume; public uint SizeHigh; public uint SizeLow; public uint Links;
        public uint IndexHigh; public uint IndexLow;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct UNICODE_STRING {
        public ushort Length; public ushort MaximumLength; public IntPtr Buffer;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct OBJECT_ATTRIBUTES {
        public int Length; public IntPtr RootDirectory; public IntPtr ObjectName;
        public uint Attributes; public IntPtr SecurityDescriptor; public IntPtr SecurityQualityOfService;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct IO_STATUS_BLOCK { public IntPtr Status; public UIntPtr Information; }
    [StructLayout(LayoutKind.Sequential)]
    private struct NATIVE_OVERLAPPED {
        public IntPtr Internal; public IntPtr InternalHigh;
        public uint Offset; public uint OffsetHigh; public IntPtr Event;
    }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle CreateFileW(string name, uint access, uint share,
        IntPtr security, uint creation, uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetFileInformationByHandle(SafeFileHandle handle,
        out BY_HANDLE_FILE_INFORMATION info);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetFinalPathNameByHandleW(SafeFileHandle handle,
        StringBuilder path, uint capacity, uint flags);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool WriteFile(IntPtr handle, IntPtr buffer,
        uint bytesToWrite, IntPtr bytesWritten, IntPtr overlapped);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetOverlappedResult(IntPtr handle, IntPtr overlapped,
        out uint bytesTransferred, bool wait);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CancelIoEx(IntPtr handle, IntPtr overlapped);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateEventW(IntPtr attributes, bool manualReset,
        bool initialState, string name);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool ReadFile(SafeFileHandle handle, byte[] buffer,
        uint bytesToRead, out uint bytesRead, IntPtr overlapped);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetFilePointerEx(SafeFileHandle handle, long distance,
        out long newPosition, uint moveMethod);
    [DllImport("ntdll.dll")]
    private static extern int NtCreateFile(out SafeFileHandle handle, uint desiredAccess,
        ref OBJECT_ATTRIBUTES attributes, out IO_STATUS_BLOCK status, IntPtr allocationSize,
        uint fileAttributes, uint shareAccess, uint disposition, uint options,
        IntPtr eaBuffer, uint eaLength);
    [DllImport("ntdll.dll")]
    private static extern int NtSetInformationFile(SafeFileHandle handle,
        out IO_STATUS_BLOCK status, IntPtr information, uint informationSize,
        int informationClass);
    [DllImport("ntdll.dll")]
    private static extern uint RtlNtStatusToDosError(uint status);
    private SafeFileHandle Handle;
    private bool Directory;
    private bool DeleteCapable;
    public string Identity { get; private set; }
    public string FinalPath { get; private set; }
    public bool LastRenameApplied { get; private set; }

    private ResticInstallerNativeAnchor() { }
    private static uint AccessFor(bool directory, bool writeData, bool deleteAccess) {
        const uint Delete = 0x00010000, Synchronize = 0x00100000, ReadAttributes = 0x80;
        const uint ReadData = 0x1, WriteData = 0x2;
        const uint ListDirectory = 0x1, AddFile = 0x2, AddSubdirectory = 0x4, Traverse = 0x20;
        return (deleteAccess ? Delete : 0) | Synchronize | ReadAttributes |
            (directory ? ListDirectory | AddFile | AddSubdirectory | Traverse : ReadData | (writeData ? WriteData : 0));
    }
    private static string ExpectedChildFinalPath(ResticInstallerNativeAnchor parent, string name) {
        return (parent.FinalPath + "\\" + name).TrimEnd('\\').ToLowerInvariant();
    }
    private static void ValidateChildName(string name) {
        if (String.IsNullOrWhiteSpace(name) || name == "." || name == ".." ||
            name.IndexOfAny(new char[] { '\\', '/', ':', '\0' }) >= 0) {
            throw new ArgumentException("child name must be one literal component");
        }
    }
    private void PopulateAndValidate(bool directory) {
        BY_HANDLE_FILE_INFORMATION info;
        if (!GetFileInformationByHandle(Handle, out info)) throw new Win32Exception(Marshal.GetLastWin32Error());
        bool actualDirectory = (info.Attributes & 0x10) != 0;
        if (actualDirectory != directory || (info.Attributes & 0x400) != 0) {
            throw new InvalidOperationException("unexpected native type or reparse point");
        }
        if (!directory && info.Links != 1) throw new InvalidOperationException("installer file must have exactly one native link");
        ulong index = ((ulong)info.IndexHigh << 32) | info.IndexLow;
        Identity = info.Volume.ToString("x8") + ":" + index.ToString("x16") + ":" + actualDirectory;
        var buffer = new StringBuilder(1024);
        uint written = GetFinalPathNameByHandleW(Handle, buffer, (uint)buffer.Capacity, 2);
        if (written == 0 || written >= buffer.Capacity) throw new Win32Exception(Marshal.GetLastWin32Error(), "native final path failed");
        FinalPath = buffer.ToString().TrimEnd('\\').ToLowerInvariant();
        Directory = directory;
    }
    private static ResticInstallerNativeAnchor FromHandle(SafeFileHandle handle, bool directory) {
        var value = new ResticInstallerNativeAnchor();
        value.Handle = handle;
        try {
            if (value.Handle == null || value.Handle.IsInvalid) throw new Win32Exception("identity lock failed");
            value.PopulateAndValidate(directory);
            return value;
        }
        catch {
            value.Dispose();
            throw;
        }
    }

    private sealed class NativeWriteOperation : IDisposable {
        private readonly SafeFileHandle File;
        private readonly IntPtr NativeFile;
        private readonly byte[] Data;
        private readonly long FileOffset;
        private readonly CancellationToken Token;
        public readonly TaskCompletionSource<uint> Completion =
            new TaskCompletionSource<uint>(TaskCreationOptions.RunContinuationsAsynchronously);
        private IntPtr Buffer, Overlapped, Event;
        private bool FileRetained;
        private int Disposed;
        private const int Admitted = 1, Reserved = 2, Rejected = 4;
        private int Ownership;
        // Failure is worker-only; dispatch rejection uses Ownership, not this field.
        private Exception Failure;

        public NativeWriteOperation(SafeFileHandle file, byte[] data, int offset,
            int count, long fileOffset, CancellationToken token) {
            Data = new byte[count];
            Array.Copy(data, offset, Data, 0, count);
            File = file; FileOffset = fileOffset; Token = token;
            try {
                File.DangerousAddRef(ref FileRetained);
                NativeFile = File.DangerousGetHandle();
            }
            catch { Dispose(); throw; }
        }
        public void Dispatch() {
            try {
                Token.ThrowIfCancellationRequested();
                // A callback may enter or finish before Queue returns, even if Queue
                // then throws. Admission, not the return value, transfers ownership.
                if (!ThreadPool.QueueUserWorkItem(Run, null)) {
                    throw new InvalidOperationException("owned write dispatch failed");
                }
            }
            catch {
                int prior;
                do { prior = Volatile.Read(ref Ownership); }
                while (Interlocked.CompareExchange(ref Ownership, prior | Rejected, prior) != prior);
                // If admission won, only that callback can release, even if it is
                // still allocating or has already completed. Never wait for it here.
                if ((prior & Admitted) == 0) Dispose();
                throw;
            }
        }
        private void Fail(Exception error) {
            if (Failure != null) return;
            Failure = error;
            Completion.TrySetException(error);
        }
        private uint ObserveCompletion() {
            const int ErrorIoIncomplete = 996, ErrorOperationAborted = 995, ErrorNotFound = 1168;
            const uint WaitObject0 = 0, WaitTimeout = 258;
            bool cancellationRequested = false, completionEventObserved = false;
            while (true) {
                try {
                    uint written;
                    if (GetOverlappedResult(NativeFile, Overlapped, out written, false)) return written;
                    int error = Marshal.GetLastWin32Error();
                    if (error == ErrorOperationAborted || completionEventObserved) {
                        Fail(error == ErrorOperationAborted && Token.IsCancellationRequested
                            ? (Exception)new OperationCanceledException("owned native write cancelled", Token)
                            : new Win32Exception(error, "owned native write completion failed"));
                        return 0;
                    }
                    if (error != ErrorIoIncomplete) {
                        Fail(new Win32Exception(error, "owned write completion query failed; exact leaf retained until completion"));
                    }
                    if (!cancellationRequested && (Token.IsCancellationRequested || Failure != null ||
                        (Volatile.Read(ref Ownership) & Rejected) != 0)) {
                        cancellationRequested = true;
                        bool cancelled = CancelIoEx(NativeFile, Overlapped);
                        int cancelError = cancelled ? 0 : Marshal.GetLastWin32Error();
                        if (!cancelled && cancelError != ErrorNotFound) {
                            Fail(new Win32Exception(cancelError, "owned write cancellation failed; exact leaf retained until completion"));
                        }
                    }
                    uint wait = WaitForSingleObject(Event, 25);
                    if (wait == WaitObject0) completionEventObserved = true;
                    else if (wait != WaitTimeout) {
                        Fail(new Win32Exception(Marshal.GetLastWin32Error(), "owned write wait failed; exact leaf retained until completion"));
                        Thread.Sleep(25);
                    }
                }
                catch (Exception error) {
                    // Observation failure is not completion. This same owner remains
                    // alive; no fallible second dispatch or caller-side close is needed.
                    Fail(error);
                    Thread.Sleep(25);
                }
            }
        }
        private void Run(object ignored) {
            // Rejection before admission owns cleanup; a late callback is a no-op.
            if (Interlocked.CompareExchange(ref Ownership, Admitted, 0) != 0) return;
            bool mayBeInFlight = false;
            uint written = 0;
            try {
                Token.ThrowIfCancellationRequested();
                Buffer = Marshal.AllocHGlobal(Data.Length);
                Marshal.Copy(Data, 0, Buffer, Data.Length);
                Event = CreateEventW(IntPtr.Zero, true, false, null);
                if (Event == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error(), "owned write event creation failed");
                var native = new NATIVE_OVERLAPPED {
                    Offset = unchecked((uint)FileOffset),
                    OffsetHigh = unchecked((uint)((ulong)FileOffset >> 32)),
                    Event = Event
                };
                Overlapped = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(NATIVE_OVERLAPPED)));
                Marshal.StructureToPtr(native, Overlapped, false);
                // Admission owns allocation, but does not reserve native submission.
                // Rejection winning this separate CAS prevents any later WriteFile.
                Token.ThrowIfCancellationRequested();
                if (Interlocked.CompareExchange(ref Ownership, Admitted | Reserved, Admitted) != Admitted) return;
                // Once reserved, keep the exact lease/resources until completion,
                // even if dispatch is rejected while the native call itself blocks.
                mayBeInFlight = true;
                bool immediate = WriteFile(NativeFile, Buffer, checked((uint)Data.Length), IntPtr.Zero, Overlapped);
                int writeError = immediate ? 0 : Marshal.GetLastWin32Error();
                if (immediate || writeError != 997) {
                    mayBeInFlight = false;
                    if (!immediate) throw new Win32Exception(writeError, "owned overlapped write failed");
                    if (!GetOverlappedResult(NativeFile, Overlapped, out written, false)) {
                        throw new Win32Exception(Marshal.GetLastWin32Error(), "owned immediate write result failed");
                    }
                }
                else {
                    written = ObserveCompletion();
                    mayBeInFlight = false;
                }
                Token.ThrowIfCancellationRequested();
                if (Failure == null && (written == 0 || written > Data.Length)) {
                    throw new InvalidOperationException("owned overlapped write made invalid progress");
                }
            }
            catch (Exception error) {
                Fail(error);
                if (mayBeInFlight) ObserveCompletion();
            }
            finally { Dispose(); }
            // This check is not atomic with dispatch rejection. Dispatch always
            // rethrows its own error before the caller can consume any Task result.
            if (Failure == null && (Volatile.Read(ref Ownership) & Rejected) == 0) Completion.TrySetResult(written);
        }
        public void Dispose() {
            if (Interlocked.Exchange(ref Disposed, 1) != 0) return;
            if (Overlapped != IntPtr.Zero) { Marshal.FreeHGlobal(Overlapped); Overlapped = IntPtr.Zero; }
            if (Buffer != IntPtr.Zero) { Marshal.FreeHGlobal(Buffer); Buffer = IntPtr.Zero; }
            if (Event != IntPtr.Zero) { CloseHandle(Event); Event = IntPtr.Zero; }
            // The outer anchor may already be disposed after a deadline. Its reference
            // cannot close the underlying handle until this exact retained lease ends.
            if (FileRetained) { FileRetained = false; File.DangerousRelease(); }
        }
    }

    private static uint WriteChunkBounded(SafeFileHandle handle, byte[] buffer, int offset,
        int count, long fileOffset, CancellationToken cancellationToken) {
        cancellationToken.ThrowIfCancellationRequested();
        var operation = new NativeWriteOperation(handle, buffer, offset, count, fileOffset, cancellationToken);
        operation.Dispatch();
        // Never run or reap native I/O on the bounded caller. On timeout the
        // dispatched owner keeps its exact handle/memory until proven completion.
        try { operation.Completion.Task.Wait(cancellationToken); }
        catch (AggregateException) { /* GetAwaiter below preserves the original error. */ }
        cancellationToken.ThrowIfCancellationRequested();
        return operation.Completion.Task.GetAwaiter().GetResult();
    }

    private static ResticInstallerNativeAnchor CreateChildFromStream(
        ResticInstallerNativeAnchor parent, string name, Stream input, long maximumBytes,
        CancellationToken cancellationToken) {
        const uint FileCreate = 2;
        var value = FromHandle(OpenRelative(parent, name, false, FileCreate, true, false, false, true), false);
        try {
            if (value.FinalPath != ExpectedChildFinalPath(parent, name)) throw new InvalidOperationException("created file native path escaped its held parent");
            var buffer = new byte[65536];
            long total = 0;
            long fileOffset = 0;
            while (true) {
                cancellationToken.ThrowIfCancellationRequested();
                int count = input.ReadAsync(buffer, 0, buffer.Length, cancellationToken).GetAwaiter().GetResult();
                if (count == 0) break;
                total = checked(total + count);
                if (total > maximumBytes) throw new InvalidOperationException("owned input exceeded bounded size");
                int offset = 0;
                while (offset < count) {
                    uint written = WriteChunkBounded(value.Handle, buffer, offset, count - offset,
                        fileOffset, cancellationToken);
                    offset += checked((int)written);
                    fileOffset = checked(fileOffset + written);
                    cancellationToken.ThrowIfCancellationRequested();
                }
            }
            // FILE_WRITE_THROUGH makes every completed overlapped write the durability boundary;
            // this avoids a separate, uncancellable FlushFileBuffers call at the cost of throughput.
            value.Recheck();
            parent.Recheck();
            string identity = value.Identity, finalPath = value.FinalPath;
            const uint FileOpen = 1;
            var transition = FromHandle(OpenRelative(parent, name, false, FileOpen, false, true, false), false);
            try {
                if (transition.Identity != identity || transition.FinalPath != finalPath) {
                    throw new InvalidOperationException("created file identity changed during write-lock transition");
                }
                value.Dispose();
                var finalValue = FromHandle(OpenRelative(parent, name, false, FileOpen, false, false, false), false);
                try {
                    if (finalValue.Identity != identity || finalValue.FinalPath != finalPath) {
                        throw new InvalidOperationException("created file identity changed during final-lock transition");
                    }
                    parent.Recheck();
                    return finalValue;
                }
                catch {
                    finalValue.Dispose();
                    throw;
                }
            }
            finally { transition.Dispose(); }
        }
        catch {
            value.Dispose();
            throw;
        }
    }
    private static SafeFileHandle OpenRelative(ResticInstallerNativeAnchor parent, string name,
        bool directory, uint disposition, bool writeData, bool shareWrite, bool deleteAccess,
        bool asynchronous = false) {
        ValidateChildName(name);
        parent.Recheck();
        IntPtr nameBuffer = IntPtr.Zero;
        IntPtr unicodePointer = IntPtr.Zero;
        SafeFileHandle handle = null;
        try {
            nameBuffer = Marshal.StringToHGlobalUni(name);
            var unicode = new UNICODE_STRING {
                Length = checked((ushort)(name.Length * 2)),
                MaximumLength = checked((ushort)(name.Length * 2)),
                Buffer = nameBuffer
            };
            unicodePointer = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(UNICODE_STRING)));
            Marshal.StructureToPtr(unicode, unicodePointer, false);
            var attributes = new OBJECT_ATTRIBUTES {
                Length = Marshal.SizeOf(typeof(OBJECT_ATTRIBUTES)),
                RootDirectory = parent.Handle.DangerousGetHandle(),
                ObjectName = unicodePointer,
                Attributes = 0x40,
                SecurityDescriptor = IntPtr.Zero,
                SecurityQualityOfService = IntPtr.Zero
            };
            IO_STATUS_BLOCK statusBlock;
            uint options = 0x00200000 | (directory ? 0x1u : 0x40u);
            options |= asynchronous ? 0x2u : 0x20u;
            uint share = 1u | ((directory || shareWrite) ? 2u : 0u);
            int status = NtCreateFile(out handle, AccessFor(directory, writeData, directory || deleteAccess), ref attributes,
                out statusBlock, IntPtr.Zero, 0x80, share, disposition, options,
                IntPtr.Zero, 0);
            if (status < 0) {
                if (handle != null) handle.Dispose();
                throw new Win32Exception((int)RtlNtStatusToDosError(unchecked((uint)status)), "relative native open failed");
            }
            return handle;
        }
        finally {
            if (unicodePointer != IntPtr.Zero) Marshal.FreeHGlobal(unicodePointer);
            if (nameBuffer != IntPtr.Zero) Marshal.FreeHGlobal(nameBuffer);
        }
    }
    public static ResticInstallerNativeAnchor Open(string path, bool directory) {
        const uint ShareRead = 1, ShareWrite = 2, OpenExisting = 3;
        const uint BackupSemantics = 0x02000000, OpenReparse = 0x00200000;
        var value = new ResticInstallerNativeAnchor();
        try {
            uint share = directory ? ShareRead | ShareWrite : ShareRead | 4u;
            value.Handle = CreateFileW(path, AccessFor(directory, false, directory), share, IntPtr.Zero,
                OpenExisting, OpenReparse | (directory ? BackupSemantics : 0), IntPtr.Zero);
            if (value.Handle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error(), "identity lock failed");
            value.PopulateAndValidate(directory);
            return value;
        }
        catch {
            value.Dispose();
            throw;
        }
    }
    public void Recheck() {
        string identity = Identity, finalPath = FinalPath;
        PopulateAndValidate(Directory);
        if (Identity != identity || FinalPath != finalPath) throw new InvalidOperationException("native path identity changed");
    }
    public static ResticInstallerNativeAnchor CreateChildDirectory(ResticInstallerNativeAnchor parent, string name) {
        const uint FileCreate = 2;
        var value = FromHandle(OpenRelative(parent, name, true, FileCreate, false, false, false), true);
        try {
            if (value.FinalPath != ExpectedChildFinalPath(parent, name)) throw new InvalidOperationException("created directory native path escaped its held parent");
            parent.Recheck();
            return value;
        }
        catch { value.Dispose(); throw; }
    }
    public static ResticInstallerNativeAnchor OpenChildDirectory(ResticInstallerNativeAnchor parent, string name) {
        const uint FileOpen = 1;
        var value = FromHandle(OpenRelative(parent, name, true, FileOpen, false, false, false), true);
        try {
            if (value.FinalPath != ExpectedChildFinalPath(parent, name)) throw new InvalidOperationException("opened directory native path escaped its held parent");
            parent.Recheck();
            return value;
        }
        catch { value.Dispose(); throw; }
    }
    public static ResticInstallerNativeAnchor OpenOrCreateChildDirectory(ResticInstallerNativeAnchor parent, string name) {
        const uint FileOpenIf = 3;
        var value = FromHandle(OpenRelative(parent, name, true, FileOpenIf, false, false, false), true);
        try {
            if (value.FinalPath != ExpectedChildFinalPath(parent, name)) throw new InvalidOperationException("directory native path escaped its held parent");
            parent.Recheck();
            return value;
        }
        catch { value.Dispose(); throw; }
    }
    public static ResticInstallerNativeAnchor OpenChildFile(ResticInstallerNativeAnchor parent, string name) {
        const uint FileOpen = 1;
        var value = FromHandle(OpenRelative(parent, name, false, FileOpen, false, false, false), false);
        try {
            if (value.FinalPath != ExpectedChildFinalPath(parent, name)) throw new InvalidOperationException("opened file native path escaped its held parent");
            parent.Recheck();
            return value;
        }
        catch { value.Dispose(); throw; }
    }
    public static ResticInstallerNativeAnchor CreateChildFile(ResticInstallerNativeAnchor parent, string name, byte[] content) {
        using (var input = new MemoryStream(content, false)) return CreateChildFromStream(parent, name, input, content.LongLength, CancellationToken.None);
    }
    public static ResticInstallerNativeAnchor DownloadToChild(
        ResticInstallerNativeAnchor parent, string name, string uri, long maximumBytes,
        int timeoutMilliseconds = 30000) {
        if (maximumBytes <= 0) throw new ArgumentOutOfRangeException("maximumBytes");
        if (timeoutMilliseconds <= 0) throw new ArgumentOutOfRangeException("timeoutMilliseconds");
        using (var deadline = new CancellationTokenSource(timeoutMilliseconds))
        using (var client = new HttpClient())
        using (var request = new HttpRequestMessage(HttpMethod.Get, uri)) {
            client.Timeout = Timeout.InfiniteTimeSpan;
            try {
                using (var response = client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, deadline.Token).GetAwaiter().GetResult()) {
                    response.EnsureSuccessStatusCode();
                    if (response.Content.Headers.ContentLength.HasValue && response.Content.Headers.ContentLength.Value > maximumBytes) {
                        throw new InvalidOperationException("download exceeded bounded size");
                    }
                    using (var input = response.Content.ReadAsStreamAsync(deadline.Token).GetAwaiter().GetResult()) {
                        return CreateChildFromStream(parent, name, input, maximumBytes, deadline.Token);
                    }
                }
            }
            catch (OperationCanceledException error) {
                throw new TimeoutException("restic archive download timed out", error);
            }
        }
    }
    public ResticInstallerNativeAnchor CopyToChild(ResticInstallerNativeAnchor parent, string name) {
        if (Directory) throw new InvalidOperationException("cannot copy a directory anchor");
        Recheck();
        long originalPosition, ignored;
        if (!SetFilePointerEx(Handle, 0, out originalPosition, 1)) throw new Win32Exception(Marshal.GetLastWin32Error(), "file position query failed");
        if (!SetFilePointerEx(Handle, 0, out ignored, 0)) throw new Win32Exception(Marshal.GetLastWin32Error(), "file rewind failed");
        try {
            using (var duplicate = new SafeFileHandle(Handle.DangerousGetHandle(), false))
            using (var input = new FileStream(duplicate, FileAccess.Read, 65536, false)) {
                return CreateChildFromStream(parent, name, input, Int64.MaxValue, CancellationToken.None);
            }
        }
        finally {
            if (!SetFilePointerEx(Handle, originalPosition, out ignored, 0)) throw new Win32Exception(Marshal.GetLastWin32Error(), "file position restore failed");
            Recheck();
        }
    }
    public ResticInstallerNativeAnchor ExtractSingleFileToChild(
        ResticInstallerNativeAnchor parent, string expectedEntryName, string targetName) {
        if (Directory) throw new InvalidOperationException("cannot extract a directory anchor");
        ValidateChildName(expectedEntryName);
        ValidateChildName(targetName);
        Recheck();
        long originalPosition, ignored;
        if (!SetFilePointerEx(Handle, 0, out originalPosition, 1)) throw new Win32Exception(Marshal.GetLastWin32Error(), "file position query failed");
        if (!SetFilePointerEx(Handle, 0, out ignored, 0)) throw new Win32Exception(Marshal.GetLastWin32Error(), "file rewind failed");
        try {
            using (var duplicate = new SafeFileHandle(Handle.DangerousGetHandle(), false))
            using (var archiveStream = new FileStream(duplicate, FileAccess.Read, 65536, false))
            using (var archive = new ZipArchive(archiveStream, ZipArchiveMode.Read, false)) {
                if (archive.Entries.Count != 1 || archive.Entries[0].FullName != expectedEntryName || archive.Entries[0].Name != expectedEntryName) {
                    throw new InvalidOperationException("restic archive contains an unexpected tree");
                }
                using (var input = archive.Entries[0].Open()) return CreateChildFromStream(parent, targetName, input, Int64.MaxValue, CancellationToken.None);
            }
        }
        finally {
            if (!SetFilePointerEx(Handle, originalPosition, out ignored, 0)) throw new Win32Exception(Marshal.GetLastWin32Error(), "file position restore failed");
            Recheck();
        }
    }
    public void RenameTo(ResticInstallerNativeAnchor parent, string name) {
        ValidateChildName(name);
        LastRenameApplied = false;
        Recheck();
        parent.Recheck();
        byte[] nameBytes = Encoding.Unicode.GetBytes(name);
        int rootOffset = IntPtr.Size == 8 ? 8 : 4;
        int lengthOffset = rootOffset + IntPtr.Size;
        int nameOffset = lengthOffset + 4;
        int bufferSize = nameOffset + nameBytes.Length + 2;
        IntPtr buffer = Marshal.AllocHGlobal(bufferSize);
        try {
            for (int offset = 0; offset < bufferSize; offset++) Marshal.WriteByte(buffer, offset, 0);
            Marshal.WriteInt32(buffer, 0, 2);
            Marshal.WriteIntPtr(buffer, rootOffset, parent.Handle.DangerousGetHandle());
            Marshal.WriteInt32(buffer, lengthOffset, nameBytes.Length);
            Marshal.Copy(nameBytes, 0, IntPtr.Add(buffer, nameOffset), nameBytes.Length);
            IO_STATUS_BLOCK statusBlock;
            int status = NtSetInformationFile(Handle, out statusBlock, buffer, (uint)bufferSize, 65);
            if (status < 0) {
                int error = (int)RtlNtStatusToDosError(unchecked((uint)status));
                throw new Win32Exception(error, "native handle rename failed: " + error);
            }
            LastRenameApplied = true;
        }
        finally { Marshal.FreeHGlobal(buffer); }
        PopulateAndValidate(Directory);
        if (FinalPath != ExpectedChildFinalPath(parent, name)) throw new InvalidOperationException("native handle rename reached unexpected path");
        parent.Recheck();
    }
    public void DeleteOwned() {
        if (!Directory && !DeleteCapable) throw new InvalidOperationException("file deletion requires identity reopen through its held parent");
        Recheck();
        IntPtr flags = Marshal.AllocHGlobal(4);
        try {
            const int FileDispositionDelete = 0x1;
            const int FileDispositionPosixSemantics = 0x2;
            const int FileDispositionIgnoreReadonlyAttribute = 0x10;
            Marshal.WriteInt32(flags, 0, FileDispositionDelete |
                FileDispositionPosixSemantics | FileDispositionIgnoreReadonlyAttribute);
            IO_STATUS_BLOCK statusBlock;
            int status = NtSetInformationFile(Handle, out statusBlock, flags, 4, 64);
            if (status < 0) {
                int error = (int)RtlNtStatusToDosError(unchecked((uint)status));
                throw new Win32Exception(error, "native handle deletion failed: " + error);
            }
        }
        finally { Marshal.FreeHGlobal(flags); }
    }
    public ResticInstallerNativeAnchor ReopenFileForDeletion(ResticInstallerNativeAnchor parent, string name) {
        if (Directory) throw new InvalidOperationException("directory deletion retains its original handle");
        ValidateChildName(name);
        Recheck();
        parent.Recheck();
        string identity = Identity, finalPath = FinalPath;
        Handle.Dispose();
        Handle = null;
        const uint FileOpen = 1;
        var value = FromHandle(OpenRelative(parent, name, false, FileOpen, false, true, true), false);
        try {
            value.DeleteCapable = true;
            if (value.Identity != identity || value.FinalPath != finalPath) {
                throw new InvalidOperationException("owned file moved or changed before deletion-handle acquisition; preserving it");
            }
            parent.Recheck();
            return value;
        }
        catch {
            value.Dispose();
            throw;
        }
    }
    public string Sha256Hex() {
        if (Directory) throw new InvalidOperationException("cannot hash a directory anchor");
        Recheck();
        long originalPosition, ignored;
        if (!SetFilePointerEx(Handle, 0, out originalPosition, 1)) throw new Win32Exception(Marshal.GetLastWin32Error(), "file position query failed");
        if (!SetFilePointerEx(Handle, 0, out ignored, 0)) throw new Win32Exception(Marshal.GetLastWin32Error(), "file rewind failed");
        try {
            using (var hash = SHA256.Create()) {
                var buffer = new byte[65536];
                while (true) {
                    uint count;
                    if (!ReadFile(Handle, buffer, (uint)buffer.Length, out count, IntPtr.Zero)) {
                        throw new Win32Exception(Marshal.GetLastWin32Error(), "anchored hash read failed");
                    }
                    if (count == 0) break;
                    hash.TransformBlock(buffer, 0, (int)count, null, 0);
                }
                hash.TransformFinalBlock(new byte[0], 0, 0);
                var text = new StringBuilder(64);
                foreach (byte item in hash.Hash) text.Append(item.ToString("x2"));
                return text.ToString();
            }
        }
        finally {
            if (!SetFilePointerEx(Handle, originalPosition, out ignored, 0)) throw new Win32Exception(Marshal.GetLastWin32Error(), "file position restore failed");
            Recheck();
        }
    }
    public void Dispose() { if (Handle != null) Handle.Dispose(); }
}
'@
}

function Open-NativeAnchor {
    param(
        [Parameter(Mandatory = $true)][string]$LiteralPath,
        [Parameter(Mandatory = $true)][bool]$Directory
    )
    Assert-NoLinkOrReparse -LiteralPath $LiteralPath
    return [ResticInstallerNativeAnchor]::Open($LiteralPath, $Directory)
}

function Assert-NativeAnchor {
    param(
        [Parameter(Mandatory = $true)]$Anchor,
        [Parameter(Mandatory = $true)][string]$LiteralPath,
        [Parameter(Mandatory = $true)][bool]$Directory
    )
    $Anchor.Recheck()
}

function Assert-NoLinkOrReparse {
    param([Parameter(Mandatory = $true)][string]$LiteralPath)
    if (-not (Test-Path -LiteralPath $LiteralPath)) { return }
    $Item = Get-Item -LiteralPath $LiteralPath -Force
    if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "refusing reparse path: $LiteralPath"
    }
    if ($null -ne $Item.LinkType -and [string]$Item.LinkType -ne '') {
        throw "refusing linked path: $LiteralPath"
    }
}

function Assert-ExistingPathChain {
    param([Parameter(Mandatory = $true)][string]$LiteralPath)
    $Full = [IO.Path]::GetFullPath($LiteralPath)
    $Current = [IO.Path]::GetPathRoot($Full)
    Assert-NoLinkOrReparse -LiteralPath $Current
    $Remainder = $Full.Substring($Current.Length)
    foreach ($Part in $Remainder.Split([IO.Path]::DirectorySeparatorChar, [StringSplitOptions]::RemoveEmptyEntries)) {
        $Current = Join-Path $Current $Part
        if (Test-Path -LiteralPath $Current) {
            Assert-NoLinkOrReparse -LiteralPath $Current
        }
    }
}

function Assert-AnchoredFileHash {
    param(
        [Parameter(Mandatory = $true)]$Anchor,
        [Parameter(Mandatory = $true)][string]$Expected,
        [Parameter(Mandatory = $true)][string]$Label
    )
    $Actual = $Anchor.Sha256Hex()
    if ($Actual -cne $Expected) { throw "$Label hash mismatch" }
}

function Assert-ResticVersion {
    param([Parameter(Mandatory = $true)][string]$Executable)
    Assert-NoLinkOrReparse -LiteralPath $Executable
    $StartInfo = [Diagnostics.ProcessStartInfo]::new()
    $StartInfo.FileName = $Executable
    $StartInfo.ArgumentList.Add('version')
    $StartInfo.UseShellExecute = $false
    $StartInfo.CreateNoWindow = $true
    $StartInfo.RedirectStandardOutput = $true
    $StartInfo.RedirectStandardError = $true
    $StartInfo.Environment.Clear()
    foreach ($Name in @('SystemRoot', 'WINDIR', 'TEMP', 'TMP')) {
        $Value = [Environment]::GetEnvironmentVariable($Name)
        if ($Value) { $StartInfo.Environment[$Name] = $Value }
    }
    $Result = [ResticInstallerProcessRunner]::Run($StartInfo, 10000, 4096)
    if ($Result.TimedOut) { throw 'restic version process timed out' }
    if ($Result.OutputTruncated) { throw 'restic version process output exceeded limit' }
    if ($Result.ExitCode -ne 0 -or $Result.Stdout -notmatch '^restic 0\.19\.1(?:\s|$)') {
        throw 'restic executable version mismatch'
    }
}

function Assert-ExactInstallation {
    param(
        [Parameter(Mandatory = $true)][string]$InstallRoot,
        $ArchiveAnchor = $null,
        $ExecutableAnchor = $null
    )
    Assert-ExistingPathChain -LiteralPath $InstallRoot
    $Children = @(Get-ChildItem -LiteralPath $InstallRoot -Force)
    $ExpectedNames = @('restic.exe', $AssetName) | Sort-Object
    $ActualNames = @($Children.Name | Sort-Object)
    if (($ActualNames -join "`n") -cne ($ExpectedNames -join "`n")) {
        throw 'refusing unexpected existing restic installation files'
    }
    foreach ($Child in $Children) {
        if ($Child.PSIsContainer) { throw 'refusing unexpected restic installation directory' }
        Assert-NoLinkOrReparse -LiteralPath $Child.FullName
    }
    $Archive = Join-Path $InstallRoot $AssetName
    $Executable = Join-Path $InstallRoot 'restic.exe'
    $OwnArchiveAnchor = $false
    $OwnExecutableAnchor = $false
    try {
        if ($null -eq $ArchiveAnchor) {
            $ArchiveAnchor = Open-NativeAnchor -LiteralPath $Archive -Directory $false
            $OwnArchiveAnchor = $true
        }
        if ($null -eq $ExecutableAnchor) {
            $ExecutableAnchor = Open-NativeAnchor -LiteralPath $Executable -Directory $false
            $OwnExecutableAnchor = $true
        }
        Assert-AnchoredFileHash -Anchor $ArchiveAnchor -Expected $ExpectedArchiveSha256 -Label 'restic archive'
        Assert-AnchoredFileHash -Anchor $ExecutableAnchor -Expected $ExpectedExecutableSha256 -Label 'restic executable'
        $ExecutableAnchor.Recheck()
        Assert-ResticVersion -Executable $Executable
        $ExecutableAnchor.Recheck()
        Assert-AnchoredFileHash -Anchor $ExecutableAnchor -Expected $ExpectedExecutableSha256 -Label 'restic executable'
    }
    finally {
        if ($OwnExecutableAnchor -and $null -ne $ExecutableAnchor) { $ExecutableAnchor.Dispose() }
        if ($OwnArchiveAnchor -and $null -ne $ArchiveAnchor) { $ArchiveAnchor.Dispose() }
    }
}

function Get-OperationEntries {
    param([Parameter(Mandatory = $true)][string]$OperationRoot)
    Assert-ExistingPathChain -LiteralPath $OperationRoot
    $Entries = [Collections.Generic.List[string]]::new()
    foreach ($Child in @(Get-ChildItem -LiteralPath $OperationRoot -Force)) {
        Assert-NoLinkOrReparse -LiteralPath $Child.FullName
        if ($Child.PSIsContainer) {
            if ($Child.Name -cnotin @('extracted', 'candidate')) {
                throw 'installer operation contains an unexpected directory'
            }
            $Entries.Add($Child.Name + '/')
            foreach ($Grandchild in @(Get-ChildItem -LiteralPath $Child.FullName -Force)) {
                Assert-NoLinkOrReparse -LiteralPath $Grandchild.FullName
                if ($Grandchild.PSIsContainer) {
                    throw 'installer operation contains an unexpected nested directory'
                }
                $Entries.Add($Child.Name + '/' + $Grandchild.Name)
            }
        }
        else {
            $Entries.Add($Child.Name)
        }
    }
    return @($Entries | Sort-Object)
}

function Assert-ExactOperationEntries {
    param(
        [Parameter(Mandatory = $true)][string]$OperationRoot,
        [Parameter(Mandatory = $true)][string[]]$Expected
    )
    $Actual = @(Get-OperationEntries -OperationRoot $OperationRoot)
    $SortedExpected = @($Expected | Sort-Object)
    if (($Actual -join "`n") -cne ($SortedExpected -join "`n")) {
        throw 'installer operation tree does not match its expected phase'
    }
}

function Assert-Owner {
    param(
        [Parameter(Mandatory = $true)]$OwnerAnchor,
        [Parameter(Mandatory = $true)][string]$OwnerValue
    )
    $OwnerAnchor.Recheck()
}

function Remove-OwnedAnchor {
    param(
        [Parameter(Mandatory = $true)][hashtable]$State,
        [Parameter(Mandatory = $true)][string]$Name,
        $ParentAnchor = $null,
        [string]$ChildName = ''
    )
    $Anchor = $State[$Name]
    if ($null -eq $Anchor) { return }
    if ($null -ne $ParentAnchor) {
        if ([string]::IsNullOrWhiteSpace($ChildName)) { throw "$Name cleanup lacks its exact child name; preserving residue" }
        $Anchor = $Anchor.ReopenFileForDeletion($ParentAnchor, $ChildName)
        $State[$Name] = $Anchor
    }
    $Anchor.DeleteOwned()
    $Anchor.Dispose()
    $State[$Name] = $null
}

function Remove-OwnedOperation {
    param(
        [Parameter(Mandatory = $true)][string]$OperationRoot,
        [Parameter(Mandatory = $true)][hashtable]$State
    )
    if ($null -eq $State.OperationAnchor) { throw 'operation cleanup lacks its ownership anchor; preserving residue' }
    $State.OperationAnchor.Recheck()
    $Allowed = @(
        '.owner',
        $AssetName,
        'extracted/',
        "extracted/$ExtractedName",
        'candidate/',
        'candidate/restic.exe',
        "candidate/$AssetName"
    )
    $Actual = @(Get-OperationEntries -OperationRoot $OperationRoot)
    foreach ($Entry in $Actual) {
        if ($Entry -cnotin $Allowed) {
            throw 'installer operation residue contains unexpected state; preserving it'
        }
    }
    Assert-Owner -OwnerAnchor $State.OwnerAnchor -OwnerValue $State.OwnerValue
    $RemovedFileCount = 0
    foreach ($Pair in @(
        @('ArchiveAnchor', $State.OperationAnchor, $AssetName),
        @('CandidateArchiveAnchor', $State.CandidateAnchor, $AssetName),
        @('CandidateExecutableAnchor', $State.CandidateAnchor, 'restic.exe'),
        @('ExtractedExecutableAnchor', $State.ExtractedAnchor, $ExtractedName)
    )) {
        $Name = $Pair[0]
        if ($null -ne $State[$Name]) {
            if ($null -eq $Pair[1]) { throw "$Name cleanup lacks its held parent; preserving residue" }
            Remove-OwnedAnchor -State $State -Name $Name -ParentAnchor $Pair[1] -ChildName $Pair[2]
            $RemovedFileCount += 1
            if ($InstallerTestFailurePoint -ceq 'PartialCleanup' -and $RemovedFileCount -eq 1) {
                throw 'injected PartialCleanup failure'
            }
        }
    }
    Remove-OwnedAnchor -State $State -Name 'CandidateAnchor'
    Remove-OwnedAnchor -State $State -Name 'ExtractedAnchor'
    if ($InstallerTestFailurePoint -ceq 'OwnerCleanup') { throw 'injected OwnerCleanup failure' }
    Remove-OwnedAnchor -State $State -Name 'OwnerAnchor' -ParentAnchor $State.OperationAnchor -ChildName '.owner'
    if ($InstallerTestFailurePoint -ceq 'RootCleanup') { throw 'injected RootCleanup failure' }
    Remove-OwnedAnchor -State $State -Name 'OperationAnchor'
}

function Publish-Candidate {
    param(
        [Parameter(Mandatory = $true)]$CandidateAnchor,
        [Parameter(Mandatory = $true)]$ResticParentAnchor,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][hashtable]$Journal
    )
    try {
        $CandidateAnchor.RenameTo($ResticParentAnchor, $Name)
        if ($InstallerTestFailurePoint -cin @('PostMovePreJournal', 'Rollback')) {
            throw "injected $InstallerTestFailurePoint failure"
        }
    }
    finally {
        if ($CandidateAnchor.LastRenameApplied) {
            $Journal.Published = $true
            $Journal.TargetAnchor = $CandidateAnchor
            $Journal.TargetIdentity = $Journal.TargetAnchor.Identity
            $Journal.TargetFinalPath = $Journal.TargetAnchor.FinalPath
        }
    }
}

function Open-ExactCandidateFileAnchors {
    param(
        [Parameter(Mandatory = $true)]$DirectoryAnchor,
        [Parameter(Mandatory = $true)][hashtable]$State
    )
    if ($null -eq $State.CandidateExecutableIdentity -or $null -eq $State.CandidateArchiveIdentity) {
        throw 'candidate file identity ledger is incomplete'
    }
    if ($null -eq $State.CandidateExecutableAnchor) {
        $State.CandidateExecutableAnchor = [ResticInstallerNativeAnchor]::OpenChildFile($DirectoryAnchor, 'restic.exe')
        if ($State.CandidateExecutableAnchor.Identity -cne $State.CandidateExecutableIdentity) {
            throw 'candidate executable identity changed while directory publication was in progress'
        }
    }
    if ($null -eq $State.CandidateArchiveAnchor) {
        $State.CandidateArchiveAnchor = [ResticInstallerNativeAnchor]::OpenChildFile($DirectoryAnchor, $AssetName)
        if ($State.CandidateArchiveAnchor.Identity -cne $State.CandidateArchiveIdentity) {
            throw 'candidate archive identity changed while directory publication was in progress'
        }
    }
    $DirectoryAnchor.Recheck()
}

$Journal = @{
    Published = $false
    Committed = $false
    TargetAnchor = $null
    TargetIdentity = $null
    TargetFinalPath = $null
}
$State = @{
    OperationAnchor = $null
    OwnerAnchor = $null
    ArchiveAnchor = $null
    ExtractedAnchor = $null
    ExtractedExecutableAnchor = $null
    CandidateAnchor = $null
    CandidateExecutableAnchor = $null
    CandidateArchiveAnchor = $null
    CandidateExecutableIdentity = $null
    CandidateArchiveIdentity = $null
    OwnerValue = $null
}
$Succeeded = $false
$AlreadyExisting = $false
$CleanupAttempted = $false
$ProjectRootAnchor = $null
$RuntimeAnchor = $null
$ToolsAnchor = $null
$ResticParentAnchor = $null
$ExistingAnchor = $null
$InstalledExecutableAnchor = $null
$InstalledArchiveAnchor = $null
$Operation = $null
$Owner = $null
$Extracted = $null
$Candidate = $null
$Archive = $null
$PrimaryError = $null
$FinalizerErrors = [Collections.Generic.List[string]]::new()
try {
    $ProjectRootAnchor = Open-NativeAnchor -LiteralPath $ProjectRoot -Directory $true
    $RuntimeAnchor = [ResticInstallerNativeAnchor]::OpenOrCreateChildDirectory($ProjectRootAnchor, '.runtime')
    $ToolsAnchor = [ResticInstallerNativeAnchor]::OpenOrCreateChildDirectory($RuntimeAnchor, 'tools')
    $ResticParentAnchor = [ResticInstallerNativeAnchor]::OpenOrCreateChildDirectory($ToolsAnchor, 'restic')
    $ProjectRootAnchor.Recheck()
    $RuntimeAnchor.Recheck()
    $ToolsAnchor.Recheck()
    $ResticParentAnchor.Recheck()

    if (Test-Path -LiteralPath $Target) {
        $ExistingAnchor = [ResticInstallerNativeAnchor]::OpenChildDirectory($ResticParentAnchor, $Version)
        Assert-ExactInstallation -InstallRoot $Target
        $ExistingAnchor.Recheck()
        $AlreadyExisting = $true
        $Succeeded = $true
    }
    else {
    $OperationName = '.install-' + [guid]::NewGuid().ToString('N')
    $Operation = Join-Path $ResticParent $OperationName
    $State.OwnerValue = [guid]::NewGuid().ToString('N')
    $Owner = Join-Path $Operation '.owner'
    $Extracted = Join-Path $Operation 'extracted'
    $Candidate = Join-Path $Operation 'candidate'
    $Archive = Join-Path $Operation $AssetName
    $State.OperationAnchor = [ResticInstallerNativeAnchor]::CreateChildDirectory($ResticParentAnchor, $OperationName)
    $State.OwnerAnchor = [ResticInstallerNativeAnchor]::CreateChildFile(
        $State.OperationAnchor,
        '.owner',
        [Text.Encoding]::UTF8.GetBytes($State.OwnerValue)
    )
    $State.ExtractedAnchor = [ResticInstallerNativeAnchor]::CreateChildDirectory($State.OperationAnchor, 'extracted')
    $State.CandidateAnchor = [ResticInstallerNativeAnchor]::CreateChildDirectory($State.OperationAnchor, 'candidate')
    Assert-ExactOperationEntries -OperationRoot $Operation -Expected @('.owner', 'extracted/', 'candidate/')
    Assert-Owner -OwnerAnchor $State.OwnerAnchor -OwnerValue $State.OwnerValue
    $State.OperationAnchor.Recheck()

    if ($InstallerTestArchivePath) {
        $TestArchiveAnchor = Open-NativeAnchor -LiteralPath ([IO.Path]::GetFullPath($InstallerTestArchivePath)) -Directory $false
        try {
            $State.ArchiveAnchor = $TestArchiveAnchor.CopyToChild($State.OperationAnchor, $AssetName)
        }
        finally { $TestArchiveAnchor.Dispose() }
    }
    else {
        $State.ArchiveAnchor = [ResticInstallerNativeAnchor]::DownloadToChild(
            $State.OperationAnchor,
            $AssetName,
            $Uri,
            67108864
        )
    }
    if ($InstallerTestFailurePoint -ceq 'UnexpectedOperationState') {
        $UnexpectedAnchor = [ResticInstallerNativeAnchor]::CreateChildFile(
            $State.OperationAnchor,
            'unknown.keep',
            [Text.Encoding]::UTF8.GetBytes('preserve')
        )
        $UnexpectedAnchor.Dispose()
    }
    Assert-ExactOperationEntries -OperationRoot $Operation -Expected @('.owner', $AssetName, 'extracted/', 'candidate/')
    Assert-Owner -OwnerAnchor $State.OwnerAnchor -OwnerValue $State.OwnerValue
    Assert-AnchoredFileHash -Anchor $State.ArchiveAnchor -Expected $ExpectedArchiveSha256 -Label 'downloaded restic archive'
    $State.ArchiveAnchor.Recheck()

    $State.ExtractedExecutableAnchor = $State.ArchiveAnchor.ExtractSingleFileToChild(
        $State.ExtractedAnchor,
        $ExtractedName,
        $ExtractedName
    )
    Assert-ExactOperationEntries -OperationRoot $Operation -Expected @(
        '.owner', $AssetName, 'extracted/', "extracted/$ExtractedName", 'candidate/'
    )
    $ExtractedExecutable = Join-Path $Extracted $ExtractedName
    Assert-AnchoredFileHash -Anchor $State.ExtractedExecutableAnchor -Expected $ExpectedExecutableSha256 -Label 'extracted restic executable'
    $State.ExtractedExecutableAnchor.Recheck()
    Assert-ResticVersion -Executable $ExtractedExecutable
    $State.ExtractedExecutableAnchor.Recheck()
    Assert-AnchoredFileHash -Anchor $State.ExtractedExecutableAnchor -Expected $ExpectedExecutableSha256 -Label 'extracted restic executable'
    $CandidateExecutable = Join-Path $Candidate 'restic.exe'
    $State.CandidateExecutableAnchor = $State.ExtractedExecutableAnchor.CopyToChild($State.CandidateAnchor, 'restic.exe')
    $CandidateArchive = Join-Path $Candidate $AssetName
    $State.CandidateArchiveAnchor = $State.ArchiveAnchor.CopyToChild($State.CandidateAnchor, $AssetName)
    Assert-ExactOperationEntries -OperationRoot $Operation -Expected @(
        '.owner', $AssetName, 'extracted/', "extracted/$ExtractedName", 'candidate/',
        'candidate/restic.exe', "candidate/$AssetName"
    )
    Assert-Owner -OwnerAnchor $State.OwnerAnchor -OwnerValue $State.OwnerValue
    Assert-ExactInstallation -InstallRoot $Candidate -ArchiveAnchor $State.CandidateArchiveAnchor -ExecutableAnchor $State.CandidateExecutableAnchor
    if (Test-Path -LiteralPath $Target) { throw 'restic target appeared during installation' }

    $State.CandidateExecutableIdentity = $State.CandidateExecutableAnchor.Identity
    $State.CandidateArchiveIdentity = $State.CandidateArchiveAnchor.Identity
    $State.CandidateExecutableAnchor.Dispose()
    $State.CandidateExecutableAnchor = $null
    $State.CandidateArchiveAnchor.Dispose()
    $State.CandidateArchiveAnchor = $null
    $State.CandidateAnchor.Recheck()
    Publish-Candidate -CandidateAnchor $State.CandidateAnchor -ResticParentAnchor $ResticParentAnchor -Name $Version -Journal $Journal
    if ($Journal.Published) { $State.CandidateAnchor = $null }
    $Journal.TargetAnchor.Recheck()
    Open-ExactCandidateFileAnchors -DirectoryAnchor $Journal.TargetAnchor -State $State
    Assert-ExactOperationEntries -OperationRoot $Operation -Expected @(
        '.owner', $AssetName, 'extracted/', "extracted/$ExtractedName"
    )
    Assert-Owner -OwnerAnchor $State.OwnerAnchor -OwnerValue $State.OwnerValue
    Assert-ExactInstallation -InstallRoot $Target -ArchiveAnchor $State.CandidateArchiveAnchor -ExecutableAnchor $State.CandidateExecutableAnchor
    $Journal.TargetAnchor.Recheck()
    $State.CandidateExecutableAnchor.Recheck()
    $State.CandidateArchiveAnchor.Recheck()
    $Journal.Committed = $true

    $InstalledExecutableAnchor = $State.CandidateExecutableAnchor
    $State.CandidateExecutableAnchor = $null
    $InstalledArchiveAnchor = $State.CandidateArchiveAnchor
    $State.CandidateArchiveAnchor = $null
    $CleanupAttempted = $true
    if ($InstallerTestFailurePoint -ceq 'PostCommitCleanup') {
        throw "injected PostCommitCleanup failure; residue=$Operation"
    }
    try {
        Remove-OwnedOperation -OperationRoot $Operation -State $State
    }
    catch {
        $Residue = if ($null -ne $State.OperationAnchor) { $Operation } else { '<none>' }
        throw "operation cleanup failed; residue=$Residue; $($_.Exception.Message)"
    }
    $Journal.TargetAnchor.Recheck()
    $InstalledExecutableAnchor.Recheck()
    $InstalledArchiveAnchor.Recheck()
    $ProjectRootAnchor.Recheck()
    $RuntimeAnchor.Recheck()
    $ToolsAnchor.Recheck()
    $ResticParentAnchor.Recheck()
    $Succeeded = $true
    }
}
catch { $PrimaryError = $_ }
finally {
    if ($Journal.Published -and -not $Journal.Committed -and $null -ne $Journal.TargetAnchor) {
        try {
            foreach ($Name in @('CandidateExecutableAnchor', 'CandidateArchiveAnchor')) {
                if ($null -ne $State[$Name]) {
                    $State[$Name].Dispose()
                    $State[$Name] = $null
                }
            }
            $Journal.TargetAnchor.Recheck()
            $Journal.TargetAnchor.RenameTo($State.OperationAnchor, 'candidate')
            if ($Journal.TargetAnchor.LastRenameApplied) {
                $Journal.Published = $false
                $State.CandidateAnchor = $Journal.TargetAnchor
                $Journal.TargetAnchor = $null
            }
            if ($InstallerTestFailurePoint -ceq 'Rollback') {
                throw 'injected Rollback failure'
            }
        }
        catch { $FinalizerErrors.Add('rollback failed: ' + $_.Exception.Message) }
    }
    if (-not $Journal.Published -and $null -ne $State.CandidateAnchor -and $null -ne $State.CandidateExecutableIdentity) {
        try { Open-ExactCandidateFileAnchors -DirectoryAnchor $State.CandidateAnchor -State $State }
        catch { $FinalizerErrors.Add('candidate identity reacquisition failed; preserving residue: ' + $_.Exception.Message) }
    }
    if ($Journal.Published -and -not $Journal.Committed) {
        foreach ($Name in @('CandidateExecutableAnchor', 'CandidateArchiveAnchor')) {
            if ($null -ne $State[$Name]) {
                try { $State[$Name].Dispose() }
                catch { $FinalizerErrors.Add("$Name close failed: " + $_.Exception.Message) }
                $State[$Name] = $null
            }
        }
    }
    if ($null -ne $State.OperationAnchor -and -not $CleanupAttempted) {
        try {
            $CleanupAttempted = $true
            Remove-OwnedOperation -OperationRoot $Operation -State $State
        }
        catch { $FinalizerErrors.Add('operation cleanup failed; residue=' + $Operation + ': ' + $_.Exception.Message) }
    }
    foreach ($Name in @(
        'CandidateArchiveAnchor', 'CandidateExecutableAnchor', 'ExtractedExecutableAnchor',
        'ArchiveAnchor', 'CandidateAnchor', 'ExtractedAnchor', 'OwnerAnchor', 'OperationAnchor'
    )) {
        if ($null -ne $State[$Name]) {
            try { $State[$Name].Dispose() }
            catch { $FinalizerErrors.Add("$Name close failed: " + $_.Exception.Message) }
            $State[$Name] = $null
        }
    }
    foreach ($Entry in @(
        @('InstalledExecutableAnchor', $InstalledExecutableAnchor),
        @('InstalledArchiveAnchor', $InstalledArchiveAnchor),
        @('TargetAnchor', $Journal.TargetAnchor),
        @('ExistingAnchor', $ExistingAnchor),
        @('ResticParentAnchor', $ResticParentAnchor),
        @('ToolsAnchor', $ToolsAnchor),
        @('RuntimeAnchor', $RuntimeAnchor),
        @('ProjectRootAnchor', $ProjectRootAnchor)
    )) {
        if ($null -ne $Entry[1]) {
            try { $Entry[1].Dispose() }
            catch { $FinalizerErrors.Add($Entry[0] + ' close failed: ' + $_.Exception.Message) }
        }
    }
}

if ($null -ne $PrimaryError -or $FinalizerErrors.Count -gt 0) {
    $Messages = [Collections.Generic.List[string]]::new()
    if ($null -ne $PrimaryError) { $Messages.Add($PrimaryError.Exception.Message) }
    foreach ($Message in $FinalizerErrors) { $Messages.Add($Message) }
    throw ($Messages -join '; ')
}
if (-not $Succeeded) { throw 'installer did not reach a committed success state' }
if ($AlreadyExisting) {
    Write-Output "restic $Version already verified at $Target"
}
else {
    Write-Output "restic $Version installed and verified at $Target"
}
