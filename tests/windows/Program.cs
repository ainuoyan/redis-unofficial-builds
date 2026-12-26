using System.Diagnostics;
using System.Globalization;
using System.Net;
using System.Net.Sockets;
using System.Text;
using RedisUnofficial.Service;
using ServiceProgram = RedisUnofficial.Service.Program;

internal static class WindowsServiceTests
{
    private static int Main()
    {
        (string Name, Action Test)[] tests =
        [
            ("defaults without JSON", () => WithConfig("", root =>
            {
                RedisConfiguration config = RedisConfiguration.Load(root);
                Equal(6379, config.Port);
                Equal<string?>(null, config.Password);
                Equal(IPAddress.Loopback, config.Bindings[0].Address);
            })),
            ("nondefault IP port and password", () => WithConfig(
                "bind 192.168.1.10\nport 16379\nrequirepass 'space # secret'\n", root =>
                {
                    RedisConfiguration config = RedisConfiguration.Load(root);
                    Equal(16379, config.Port);
                    Equal("192.168.1.10", config.Bindings[0].Address.ToString());
                    Equal("space # secret", config.Password);
                })),
            ("last directive wins", () => WithConfig(
                "port 6379\nPoRt 16379\nrequirepass old\nrequirepass new\nbind 0.0.0.0\nbind ::1\n", root =>
                {
                    RedisConfiguration config = RedisConfiguration.Load(root);
                    Equal(16379, config.Port);
                    Equal("new", config.Password);
                    Equal(IPAddress.IPv6Loopback, config.Bindings[0].Address);
                })),
            ("quoted hex and UTF8", () => WithConfig("requirepass \"x\\x23\\xe5\\xaf\\x86\\xe7\\xa0\\x81\\t\\\"y\"\n", root =>
                Equal("x#密码\t\"y", RedisConfiguration.Load(root).Password))),
            ("single quotes and unquoted backslash", () =>
            {
                Equal("it's\\literal", RedisConfiguration.Tokenize("'it\\'s\\literal'")[0]);
                Equal("abc\\def#xyz", RedisConfiguration.Tokenize("abc\\def#xyz")[0]);
                Equal("prefix space", RedisConfiguration.Tokenize("prefix\" space\"")[0]);
            }),
            ("empty password clears auth", () => WithConfig("requirepass old\nrequirepass \"\"\n", root =>
                Equal<string?>(null, RedisConfiguration.Load(root).Password))),
            ("masterauth is not client auth", () => WithConfig("masterauth replication-secret\n", root =>
                Equal<string?>(null, RedisConfiguration.Load(root).Password))),
            ("wildcard bind uses loopback", () => WithConfig("bind 0.0.0.0 -::\n", root =>
            {
                RedisConfiguration config = RedisConfiguration.Load(root);
                Equal(IPAddress.Loopback, config.Bindings[0].Address);
                Equal(IPAddress.IPv6Loopback, config.Bindings[1].Address);
                Equal(true, config.Bindings[1].Optional);
            })),
            ("prefer explicitly bound loopback", () => WithConfig("bind 192.168.1.10 127.0.0.1\n", root =>
                Equal(IPAddress.Loopback, RedisConfiguration.Load(root).Bindings[0].Address))),
            ("include uses Redis cwd and ordering", () => WithConfig(
                "dir data\ninclude ../conf/site.conf\nport 16380\n", root =>
                {
                    Write(root, "conf/site.conf", "port 16379\nrequirepass included\ninclude ../conf/next.conf\n");
                    Write(root, "conf/next.conf", "bind 192.168.1.10\n");
                    RedisConfiguration config = RedisConfiguration.Load(root);
                    Equal(16380, config.Port);
                    Equal("included", config.Password);
                    Equal("192.168.1.10", config.Bindings[0].Address.ToString());
                })),
            ("include can repeat without a cycle", () => WithConfig(
                "include conf/site.conf\nport 16380\ninclude conf/site.conf\n", root =>
                {
                    Write(root, "conf/site.conf", "port 16379\n");
                    Equal(16379, RedisConfiguration.Load(root).Port);
                })),
            ("include dir changes propagate to parent", () => WithConfig(
                "include conf/site.conf\ninclude ../conf/next.conf\n", root =>
                {
                    Write(root, "conf/site.conf", "dir data\n");
                    Write(root, "conf/next.conf", "port 16379\n");
                    Equal(16379, RedisConfiguration.Load(root).Port);
                })),
            ("include cycle", () => WithConfig("include conf/redis.conf\n", root => Reject(root, "cycle"))),
            ("include depth limit", () => WithConfig("include conf/0.conf\n", root =>
            {
                for (int i = 0; i < 17; i++) Write(root, $"conf/{i}.conf", $"include conf/{i + 1}.conf\n");
                Reject(root, "limit");
            })),
            ("include file count limit", () => WithConfig(string.Concat(Enumerable.Repeat("include conf/empty.conf\n", 65)), root =>
            {
                Write(root, "conf/empty.conf", "");
                Reject(root, "limit");
            })),
            ("include traversal rejected", () => WithConfig("include ../outside.conf\n", root => Reject(root, "inside"))),
            ("include globs rejected explicitly", () => WithConfig("include conf/*.conf\n", root => Reject(root, "globs"))),
            ("include symlink rejected", () => WithConfig("include conf/link.conf\n", root =>
            {
                if (OperatingSystem.IsWindows()) return; // Unix CI exercises the same reparse-point guard.
                Write(root, "conf/real.conf", "port 16379\n");
                File.CreateSymbolicLink(Path.Combine(root, "conf/link.conf"), "real.conf");
                Reject(root, "reparse");
            })),
            ("missing include fails closed", () => WithConfig("include conf/missing.conf\n", root =>
                Throws<IOException>(() => RedisConfiguration.Load(root)))),
            ("port zero rejected", () => WithConfig("port 0\n", root => Reject(root, "plain TCP"))),
            ("invalid ports", () =>
            {
                foreach (string port in new[] { "-1", "65536", "1e3", "999999999999999999", "abc" })
                    WithConfig($"port {port}\n", root => Reject(root, "port"));
            }),
            ("no trailing inline comments", () => WithConfig("port 16379 # comment\n", root => Reject(root, "argument count"))),
            ("no unsupported hostname binds", () => WithConfig("bind not-a-local-IP\n", root => Reject(root, "numeric"))),
            ("ACL file fails clearly", () => WithConfig("aclfile conf/users.acl\n", root => Reject(root, "aclfile"))),
            ("inline ACL fails without disclosing password", () => WithConfig("user app on >dont-print-this +@all\n", root =>
                Reject(root, "ACL", "dont-print-this"))),
            ("daemonization rejected", () => WithConfig("daemonize yes\n", root => Reject(root, "daemonize no"))),
            ("daemonization final value wins", () => WithConfig("daemonize yes\ndaemonize no\n", root => RedisConfiguration.Load(root))),
            ("supervision rejected", () => WithConfig("supervised systemd\n", root => Reject(root, "supervised no"))),
            ("TLS rejected", () => WithConfig("tls-port 6380\n", root => Reject(root, "TLS"))),
            ("renamed control commands rejected", () =>
            {
                foreach (string command in new[] { "PING", "AUTH", "SHUTDOWN" })
                    WithConfig($"rename-command {command} hidden\n", root => Reject(root, "unrenamed"));
            }),
            ("sentinel rejected", () => WithConfig("sentinel monitor primary 127.0.0.1 6379 1\n", root => Reject(root, "Sentinel"))),
            ("unbalanced quote hides secret", () => WithConfig("requirepass \"dont-print-this\n", root =>
                Reject(root, "quote", "dont-print-this"))),
            ("quote suffix rejected", () => WithConfig("requirepass \"dont-print-quote-value\"suffix\n", root =>
                Reject(root, "closing quote", "dont-print-quote-value"))),
            ("NUL escape rejected", () => WithConfig("requirepass \"a\\x00b\"\n", root => Reject(root, "NUL"))),
            ("invalid escaped UTF8 rejected", () => WithConfig("requirepass \"\\xff\"\n", root => Reject(root, "UTF-8"))),
            ("BOM rejected", () => WithConfig("\uFEFFport 16379\n", root => Reject(root, "BOM"))),
            ("oversized line rejected", () => WithConfig(new string('x', 65537), root => Reject(root, "line exceeds"))),
            ("oversized config rejected", () => WithConfig(new string('x', 4 * 1024 * 1024 + 1), root => Reject(root, "4 MiB"))),
            ("legacy JSON ignored", () => WithConfig("port 16379\nrequirepass current\n", root =>
            {
                Write(root, "RedisService.json", "not even JSON");
                Equal("current", RedisConfiguration.Load(root).Password);
            })),
            ("stop settings retain startup credentials", () => WithConfig("port 16379\nrequirepass old\n", root =>
            {
                RedisConfiguration config = RedisConfiguration.Load(root);
                ServiceProgram.Settings settings = new(config.ConfigPath, "127.0.0.1", config.Port, config.Password);
                Write(root, "conf/redis.conf", "port 26379\nrequirepass new\n");
                Equal(16379, settings.Port);
                Equal("old", settings.Password);
                Equal(26379, RedisConfiguration.Load(root).Port);
            })),
            ("occupied endpoint fails before Redis starts", () =>
            {
                TcpListener listener = new(IPAddress.Loopback, 0);
                listener.Server.ExclusiveAddressUse = true;
                listener.Start();
                try
                {
                    int port = ((IPEndPoint)listener.LocalEndpoint).Port;
                    WithConfig($"bind 127.0.0.1\nport {port}\n", root =>
                        Throws<InvalidOperationException>(() => ServiceProgram.SelectEndpoint(RedisConfiguration.Load(root))));
                }
                finally { listener.Stop(); }
            }),
            ("optional IPv6 loopback or IPv4 fallback", () =>
            {
                TcpListener listener = new(IPAddress.Loopback, 0);
                listener.Start();
                int port = ((IPEndPoint)listener.LocalEndpoint).Port;
                listener.Stop();
                WithConfig($"bind -::1 127.0.0.1\nport {port}\n", root =>
                {
                    string address = ServiceProgram.SelectEndpoint(RedisConfiguration.Load(root));
                    Equal(true, address is "::1" or "127.0.0.1");
                });
            }),
            ("culture-independent parsing", () =>
            {
                CultureInfo previous = CultureInfo.CurrentCulture;
                try
                {
                    CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("tr-TR");
                    WithConfig("BIND 127.0.0.1\nPORT 16379\nREQUIREPASS secret\n", root =>
                        Equal(16379, RedisConfiguration.Load(root).Port));
                }
                finally { CultureInfo.CurrentCulture = previous; }
            }),
            ("service log writer preserves order and UTC ISO-8601 format", () => WithTempDir(root =>
            {
                string logPath = Path.Combine(root, "log", "service-wrapper.log");
                using (ServiceLogWriter unused = new(logPath))
                {
                    Equal(false, File.Exists(logPath));
                    Equal(0, unused.OpenCount);
                }
                Equal(false, File.Exists(logPath));

                using (ServiceLogWriter writer = new(logPath))
                {
                    for (int i = 0; i < 50; i++)
                    {
                        Equal(true, writer.Enqueue($"line-{i}"));
                    }
                }

                string[] lines = File.ReadAllLines(logPath);
                Equal(50, lines.Length);
                for (int i = 0; i < 50; i++)
                {
                    int space = lines[i].IndexOf(' ');
                    Equal(true, space > 0);
                    string timestamp = lines[i][..space];
                    string message = lines[i][(space + 1)..];
                    Equal(true, DateTimeOffset.TryParseExact(
                        timestamp,
                        "O",
                        CultureInfo.InvariantCulture,
                        DateTimeStyles.RoundtripKind,
                        out DateTimeOffset parsed));
                    Equal(TimeSpan.Zero, parsed.Offset);
                    Equal($"line-{i}", message);
                }
            })),
            ("service log writer handles concurrent stdout and stderr logging", () => WithTempDir(root =>
            {
                string logPath = Path.Combine(root, "log", "service-wrapper.log");
                const int perStream = 500;
                int openCount;
                using (ServiceLogWriter writer = new(logPath, capacity: 4096))
                {
                    Task stdoutTask = Task.Run(() =>
                    {
                        for (int i = 0; i < perStream; i++)
                            ServiceProgram.LogRedisOutput("stdout", $"out-{i}", password: null, writer);
                    });
                    Task stderrTask = Task.Run(() =>
                    {
                        for (int i = 0; i < perStream; i++)
                            ServiceProgram.LogRedisOutput("stderr", $"err-{i}", password: null, writer);
                    });
                    Task.WaitAll(stdoutTask, stderrTask);
                    writer.Dispose();
                    openCount = writer.OpenCount;
                }

                string[] lines = File.ReadAllLines(logPath);
                Equal(perStream * 2, lines.Length);
                Equal(1, openCount);
                int stdoutCount = lines.Count(line => line.Contains(" redis stdout: out-", StringComparison.Ordinal));
                int stderrCount = lines.Count(line => line.Contains(" redis stderr: err-", StringComparison.Ordinal));
                Equal(perStream, stdoutCount);
                Equal(perStream, stderrCount);
            })),
            ("service log writer redacts passwords and ignores empty lines", () => WithTempDir(root =>
            {
                string logPath = Path.Combine(root, "log", "service-wrapper.log");
                using (ServiceLogWriter writer = new(logPath))
                {
                    ServiceProgram.LogRedisOutput("stdout", null, "super-secret", writer);
                    ServiceProgram.LogRedisOutput("stdout", "", "super-secret", writer);
                    ServiceProgram.LogRedisOutput("stdout", "AUTH super-secret ok super-secret", "super-secret", writer);
                    ServiceProgram.LogRedisOutput("stderr", "plain message", null, writer);
                }

                string[] lines = File.ReadAllLines(logPath);
                Equal(2, lines.Length);
                Equal(false, lines[0].Contains("super-secret", StringComparison.Ordinal));
                Equal(true, lines[0].EndsWith(" redis stdout: AUTH [redacted] ok [redacted]", StringComparison.Ordinal));
                Equal(true, lines[1].EndsWith(" redis stderr: plain message", StringComparison.Ordinal));
            })),
            ("service log writer drops oldest entries when bounded queue overflows", () => WithTempDir(root =>
            {
                string logPath = Path.Combine(root, "log", "service-wrapper.log");
                using ManualResetEventSlim consumerStarted = new(false);
                using ManualResetEventSlim releaseConsumer = new(false);
                using ServiceLogWriter writer = new(
                    logPath,
                    capacity: 4,
                    writerFactory: path =>
                    {
                        consumerStarted.Set();
                        releaseConsumer.Wait(TimeSpan.FromSeconds(5));
                        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                        FileStream stream = new(path, FileMode.Append, FileAccess.Write, FileShare.ReadWrite | FileShare.Delete);
                        return new StreamWriter(stream, new UTF8Encoding(false));
                    });

                Equal(true, writer.Enqueue("trigger-0"));
                Equal(true, consumerStarted.Wait(TimeSpan.FromSeconds(5)));

                for (int i = 1; i <= 20; i++)
                {
                    Equal(true, writer.Enqueue($"msg-{i}"));
                }

                releaseConsumer.Set();
                writer.Dispose();

                string[] lines = File.ReadAllLines(logPath);
                Equal(5, lines.Length); // trigger-0 + newest 4 entries (msg-17..msg-20)
                Equal(true, lines[0].EndsWith(" trigger-0", StringComparison.Ordinal));
                Equal(true, lines[1].EndsWith(" msg-17", StringComparison.Ordinal));
                Equal(true, lines[4].EndsWith(" msg-20", StringComparison.Ordinal));
            })),
            ("service log writer flushes cleanly on dispose and honors shutdown timeout", () => WithTempDir(root =>
            {
                string logPath = Path.Combine(root, "log", "service-wrapper.log");
                ServiceLogWriter writer = new(logPath);
                for (int i = 0; i < 100; i++)
                {
                    Equal(true, writer.Enqueue($"flush-{i}"));
                }
                writer.Dispose();
                writer.Dispose(); // Idempotent dispose.
                Equal(100, File.ReadAllLines(logPath).Length);
                Equal(false, writer.Enqueue("after-dispose"));

                using ManualResetEventSlim stallStarted = new(false);
                using ManualResetEventSlim releaseStall = new(false);
                ServiceLogWriter stalled = new(
                    Path.Combine(root, "log", "stalled.log"),
                    disposeTimeout: TimeSpan.FromMilliseconds(150),
                    writerFactory: _ =>
                    {
                        stallStarted.Set();
                        releaseStall.Wait(TimeSpan.FromSeconds(5));
                        return new StreamWriter(Stream.Null);
                    });
                try
                {
                    Equal(true, stalled.Enqueue("stalled-line"));
                    Equal(true, stallStarted.Wait(TimeSpan.FromSeconds(5)));
                    Stopwatch sw = Stopwatch.StartNew();
                    stalled.Dispose();
                    sw.Stop();
                    Equal(true, sw.Elapsed < TimeSpan.FromSeconds(2));
                }
                finally
                {
                    releaseStall.Set();
                }
            })),
            ("service log writer recovers after external file deletion and write failures", () => WithTempDir(root =>
            {
                string logPath = Path.Combine(root, "log", "service-wrapper.log");
                using (ServiceLogWriter writer = new(logPath))
                {
                    Equal(true, writer.Enqueue("before-delete"));
                    WaitUntil(() =>
                    {
                        if (!File.Exists(logPath)) return false;
                        using FileStream input = new(logPath, FileMode.Open, FileAccess.Read,
                            FileShare.ReadWrite | FileShare.Delete);
                        using StreamReader reader = new(input);
                        return reader.ReadToEnd().Contains("before-delete", StringComparison.Ordinal);
                    });
                    File.Delete(logPath);
                    Equal(false, File.Exists(logPath));

                    Equal(true, writer.Enqueue("after-delete"));
                    writer.Dispose();
                    Equal(true, writer.OpenCount >= 2);
                }

                string[] recreated = File.ReadAllLines(logPath);
                Equal(1, recreated.Length);
                Equal(true, recreated[0].EndsWith(" after-delete", StringComparison.Ordinal));

                // Write failure recovery: broken writer is disposed and reopened lazily.
                string recoveryPath = Path.Combine(root, "log", "recovery.log");
                int attempts = 0;
                bool brokenDisposed = false;
                using (ServiceLogWriter recoveryWriter = new(
                    recoveryPath,
                    writerFactory: path =>
                    {
                        if (Interlocked.Increment(ref attempts) == 1)
                        {
                            return new StreamWriter(new FailingWriteStream(() => brokenDisposed = true));
                        }
                        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                        FileStream stream = new(path, FileMode.Append, FileAccess.Write, FileShare.ReadWrite | FileShare.Delete);
                        return new StreamWriter(stream, new UTF8Encoding(false));
                    }))
                {
                    Equal(true, recoveryWriter.Enqueue("fail-first"));
                    WaitUntil(() => brokenDisposed);
                    Equal(true, recoveryWriter.Enqueue("succeed-second"));
                    recoveryWriter.Dispose();
                    Equal(2, recoveryWriter.OpenCount);
                }

                string[] recovered = File.ReadAllLines(recoveryPath);
                Equal(1, recovered.Length);
                Equal(true, recovered[0].EndsWith(" succeed-second", StringComparison.Ordinal));
            })),
            ("service log writer burst benchmark for 10000 lines", () => WithTempDir(root =>
            {
                const int lineCount = 10_000;
                string syncDir = Path.Combine(root, "sync-log");
                string syncPath = Path.Combine(syncDir, "service-wrapper.log");
                object syncLock = new();

                Stopwatch syncSw = Stopwatch.StartNew();
                for (int i = 0; i < lineCount; i++)
                {
                    lock (syncLock)
                    {
                        Directory.CreateDirectory(syncDir);
                        File.AppendAllText(
                            syncPath,
                            $"{DateTimeOffset.UtcNow.ToString("O", CultureInfo.InvariantCulture)} redis stdout: burst-line-{i}{Environment.NewLine}");
                    }
                }
                syncSw.Stop();

                string bufferedPath = Path.Combine(root, "buffered-log", "service-wrapper.log");
                int openCount;
                Stopwatch enqueueSw = Stopwatch.StartNew();
                Stopwatch bufferedTotalSw = Stopwatch.StartNew();
                using (ServiceLogWriter writer = new(bufferedPath, capacity: 16_384))
                {
                    for (int i = 0; i < lineCount; i++)
                    {
                        ServiceProgram.LogRedisOutput("stdout", $"burst-line-{i}", password: null, writer);
                    }
                    enqueueSw.Stop();
                    writer.Dispose();
                    bufferedTotalSw.Stop();
                    openCount = writer.OpenCount;
                }

                Equal(lineCount, File.ReadAllLines(syncPath).Length);
                Equal(lineCount, File.ReadAllLines(bufferedPath).Length);
                Equal(1, openCount);
                Equal(true, enqueueSw.Elapsed < syncSw.Elapsed);
                Equal(true, bufferedTotalSw.Elapsed < syncSw.Elapsed);
                Console.WriteLine(
                    $"  [benchmark 10k lines] sync(10000 opens)={syncSw.Elapsed.TotalMilliseconds:F1}ms, " +
                    $"buffered(1 open) enqueue={enqueueSw.Elapsed.TotalMilliseconds:F1}ms total={bufferedTotalSw.Elapsed.TotalMilliseconds:F1}ms");
            })),
            ("TCP probe unauthenticated PING", () =>
            {
                string[]? received = null;
                WithMockRedisServer(1, (stream, _) =>
                {
                    received = ReadRespCommand(stream);
                    WriteAscii(stream, "+PONG\r\n");
                }, port =>
                {
                    ServiceProgram.Settings settings = new("conf/redis.conf", "127.0.0.1", port, null);
                    Equal(true, ServiceProgram.ProbeRedis(settings, TimeSpan.FromSeconds(2)));
                });
                Equal(true, received is ["PING"]);
            }),
            ("TCP probe authenticated AUTH plus PING", () =>
            {
                const string password = "space # 密码 \"secret\"";
                string[]? authCommand = null;
                string[]? pingCommand = null;
                WithMockRedisServer(1, (stream, _) =>
                {
                    authCommand = ReadRespCommand(stream);
                    WriteAscii(stream, "+OK\r\n");
                    pingCommand = ReadRespCommand(stream);
                    WriteAscii(stream, "+PONG\r\n");
                }, port =>
                {
                    ServiceProgram.Settings settings = new("conf/redis.conf", "127.0.0.1", port, password);
                    Equal(true, ServiceProgram.ProbeRedis(settings, TimeSpan.FromSeconds(2)));
                });
                Equal(true, authCommand is ["AUTH", password]);
                Equal(true, pingCommand is ["PING"]);
            }),
            ("TCP probe auth failure does not send PING or disclose password", () =>
            {
                const string secret = "super-secret-auth-token-do-not-leak";
                bool receivedSecondCommand = false;
                string? capturedError = null;
                WithMockRedisServer(1, (stream, _) =>
                {
                    string[]? authCommand = ReadRespCommand(stream);
                    Equal(true, authCommand is ["AUTH", secret]);
                    WriteAscii(stream, "-WRONGPASS invalid username-password pair\r\n");
                    stream.ReadTimeout = 150;
                    try
                    {
                        if (stream.ReadByte() != -1)
                        {
                            receivedSecondCommand = true;
                        }
                    }
                    catch (IOException)
                    {
                        // Timeout or closed connection without PING is expected.
                    }
                }, port =>
                {
                    try
                    {
                        ServiceProgram.Settings settings = new("conf/redis.conf", "127.0.0.1", port, secret);
                        Equal(false, ServiceProgram.ProbeRedis(settings, TimeSpan.FromSeconds(2)));
                    }
                    catch (Exception exception)
                    {
                        capturedError = exception.ToString();
                    }
                });
                Equal<string?>(null, capturedError);
                Equal(false, receivedSecondCommand);
            }),
            ("TCP probe rejects incomplete reads and refused connections", () =>
            {
                WithMockRedisServer(2, (stream, attempt) =>
                {
                    _ = ReadRespCommand(stream);
                    WriteAscii(stream, attempt == 1 ? "+PO" : "+PONG\n");
                }, port =>
                {
                    ServiceProgram.Settings settings = new("conf/redis.conf", "127.0.0.1", port, null);
                    Equal(false, ServiceProgram.ProbeRedis(settings, TimeSpan.FromSeconds(2)));
                    Equal(false, ServiceProgram.ProbeRedis(settings, TimeSpan.FromSeconds(2)));
                });

                TcpListener unused = new(IPAddress.Loopback, 0);
                unused.Start();
                int closedPort = ((IPEndPoint)unused.LocalEndpoint).Port;
                unused.Stop();
                ServiceProgram.Settings closedSettings = new("conf/redis.conf", "127.0.0.1", closedPort, null);
                Equal(false, ServiceProgram.ProbeRedis(closedSettings, TimeSpan.FromSeconds(1)));
            }),
            ("WaitForRedis retries -LOADING with capped backoff and fast readiness", () =>
            {
                int attempts = 0;
                TimeSpan readinessElapsed = TimeSpan.Zero;
                WithMockRedisServer(3, (stream, attempt) =>
                {
                    attempts = attempt;
                    string[]? command = ReadRespCommand(stream);
                    Equal(true, command is ["PING"]);
                    WriteAscii(stream, attempt < 3
                        ? "-LOADING Redis is loading the dataset in memory\r\n"
                        : "+PONG\r\n");
                }, port =>
                {
                    using ManualResetEventSlim processExited = new(false);
                    using ManualResetEventSlim stopRequested = new(false);
                    ServiceProgram.Settings settings = new("conf/redis.conf", "127.0.0.1", port, null);
                    Stopwatch timer = Stopwatch.StartNew();
                    bool ready = ServiceProgram.WaitForRedis(
                        settings,
                        process: null,
                        processExited,
                        stopRequested,
                        TimeSpan.FromSeconds(5));
                    timer.Stop();
                    readinessElapsed = timer.Elapsed;
                    Equal(true, ready);
                });
                Equal(3, attempts);
                // Old behavior slept 500ms per retry + 100ms after PONG (>1100ms); backoff 25ms + 50ms is much faster.
                Equal(true, readinessElapsed < TimeSpan.FromMilliseconds(500));
            }),
            ("WaitForRedis wakes immediately when process exits during backoff", () =>
            {
                using ManualResetEventSlim processExited = new(false);
                using ManualResetEventSlim stopRequested = new(false);
                TcpListener unused = new(IPAddress.Loopback, 0);
                unused.Start();
                int closedPort = ((IPEndPoint)unused.LocalEndpoint).Port;
                unused.Stop();

                Task signalTask = Task.Run(() =>
                {
                    Thread.Sleep(40);
                    processExited.Set();
                });

                ServiceProgram.Settings settings = new("conf/redis.conf", "127.0.0.1", closedPort, null);
                Stopwatch timer = Stopwatch.StartNew();
                bool ready = ServiceProgram.WaitForRedis(
                    settings,
                    process: null,
                    processExited,
                    stopRequested,
                    TimeSpan.FromSeconds(5));
                timer.Stop();
                signalTask.GetAwaiter().GetResult();

                Equal(false, ready);
                Equal(true, timer.Elapsed < TimeSpan.FromMilliseconds(500));
            }),
            ("WaitForRedis interrupts a pending PING on stop or exit", () =>
            {
                foreach (bool stop in new[] { false, true })
                {
                    using ManualResetEventSlim processExited = new(false);
                    using ManualResetEventSlim stopRequested = new(false);
                    using ManualResetEventSlim finished = new(false);
                    WithMockRedisServer(1, (stream, _) =>
                    {
                        Equal("PING", ReadRespCommand(stream)![0]);
                        (stop ? stopRequested : processExited).Set();
                        Equal(true, finished.Wait(TimeSpan.FromMilliseconds(500)));
                    }, port =>
                    {
                        ServiceProgram.Settings settings = new("conf/redis.conf", "127.0.0.1", port, null);
                        bool ready = ServiceProgram.WaitForRedis(settings, null, processExited,
                            stopRequested, TimeSpan.FromSeconds(5));
                        finished.Set();
                        Equal(false, ready);
                    });
                }
            }),
            ("WaitForStopOrExit wakes immediately on child exit", () =>
            {
                using Process child = CreateTestChildProcess(delayMs: 50, exitCode: 42);
                using ManualResetEventSlim processExited = new(false);
                using ManualResetEventSlim stopRequested = new(false);
                Stopwatch exitTimer = new();
                EventHandler onExited = ServiceProgram.SubscribeProcessExit(child, processExited);
                EventHandler markExit = (_, _) => exitTimer.Start();
                child.Exited += markExit;
                try
                {
                    Equal(true, child.Start());
                    if (child.HasExited)
                    {
                        exitTimer.Start();
                        processExited.Set();
                    }

                    InvalidOperationException? thrown = null;
                    try
                    {
                        ServiceProgram.WaitForStopOrExit(child, processExited, stopRequested);
                    }
                    catch (InvalidOperationException exception)
                    {
                        thrown = exception;
                    }
                    TimeSpan wakeLatency = exitTimer.Elapsed;

                    Equal(true, thrown is not null);
                    Equal(true, thrown!.Message.Contains("42", StringComparison.Ordinal));
                    Equal(true, wakeLatency < TimeSpan.FromMilliseconds(200));
                }
                finally
                {
                    child.Exited -= markExit;
                    child.Exited -= onExited;
                    if (!child.HasExited)
                    {
                        child.Kill(entireProcessTree: true);
                        child.WaitForExit(5_000);
                    }
                }
            }),
            ("WaitForStopOrExit returns cleanly when stop is requested", () =>
            {
                using Process child = CreateTestChildProcess(delayMs: 5_000, exitCode: 0);
                using ManualResetEventSlim processExited = new(false);
                using ManualResetEventSlim stopRequested = new(false);
                EventHandler onExited = ServiceProgram.SubscribeProcessExit(child, processExited);
                try
                {
                    Equal(true, child.Start());
                    Task stopTask = Task.Run(() =>
                    {
                        Thread.Sleep(30);
                        stopRequested.Set();
                    });
                    Stopwatch timer = Stopwatch.StartNew();
                    ServiceProgram.WaitForStopOrExit(child, processExited, stopRequested);
                    timer.Stop();
                    stopTask.GetAwaiter().GetResult();

                    Equal(true, timer.Elapsed < TimeSpan.FromMilliseconds(500));
                    Equal(false, child.HasExited);
                }
                finally
                {
                    child.Exited -= onExited;
                    if (!child.HasExited)
                    {
                        child.Kill(entireProcessTree: true);
                        child.WaitForExit(5_000);
                    }
                }
            })
        ];
        int failures = 0;
        foreach ((string name, Action test) in tests)
        {
            try { test(); Console.WriteLine($"PASS {name}"); }
            catch (Exception exception) { failures++; Console.Error.WriteLine($"FAIL {name}: {exception.Message}"); }
        }
        Console.WriteLine($"Windows service tests: {tests.Length - failures} passed, {failures} failed.");
        return failures == 0 ? 0 : 1;
    }

    private static void WithTempDir(Action<string> test)
    {
        string root = Directory.CreateTempSubdirectory("redis-wrapper-log-test-").FullName;
        try { test(root); }
        finally { Directory.Delete(root, recursive: true); }
    }

    private static void WaitUntil(Func<bool> condition, int timeoutMs = 5000)
    {
        Stopwatch sw = Stopwatch.StartNew();
        while (sw.ElapsedMilliseconds < timeoutMs)
        {
            if (condition()) return;
            Thread.Sleep(10);
        }
        throw new Exception("Timed out waiting for condition.");
    }

    private sealed class FailingWriteStream(Action onDispose) : Stream
    {
        public override bool CanRead => false;
        public override bool CanSeek => false;
        public override bool CanWrite => true;
        public override long Length => 0;
        public override long Position { get => 0; set => throw new NotSupportedException(); }
        public override void Flush() => throw new IOException("Simulated disk failure on flush.");
        public override int Read(byte[] buffer, int offset, int count) => throw new NotSupportedException();
        public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => throw new IOException("Simulated disk failure on write.");
        protected override void Dispose(bool disposing)
        {
            onDispose();
            base.Dispose(disposing);
        }
    }

    private static void WithConfig(string config, Action<string> test)
    {
        string root = Directory.CreateTempSubdirectory("redis-wrapper-test-空 格-").FullName;
        try
        {
            Directory.CreateDirectory(Path.Combine(root, "conf"));
            Directory.CreateDirectory(Path.Combine(root, "data"));
            Write(root, "conf/redis.conf", config);
            test(root);
        }
        finally { Directory.Delete(root, recursive: true); }
    }

    private static void Write(string root, string name, string contents) =>
        File.WriteAllText(Path.Combine(root, name), contents, new UTF8Encoding(false));

    private static void Equal<T>(T expected, T actual)
    {
        if (!EqualityComparer<T>.Default.Equals(expected, actual)) throw new Exception("Values differ.");
    }

    private static void Throws<T>(Action test) where T : Exception
    {
        try { test(); }
        catch (T) { return; }
        throw new Exception($"Expected {typeof(T).Name}.");
    }

    private static void WithMockRedisServer(int expectedConnections, Action<NetworkStream, int> handleConnection, Action<int> test)
    {
        TcpListener listener = new(IPAddress.Loopback, 0);
        listener.Start();
        int port = ((IPEndPoint)listener.LocalEndpoint).Port;
        Exception? serverError = null;
        Task serverTask = Task.Run(() =>
        {
            try
            {
                for (int attempt = 1; attempt <= expectedConnections; attempt++)
                {
                    using TcpClient client = listener.AcceptTcpClient();
                    client.NoDelay = true;
                    using NetworkStream stream = client.GetStream();
                    handleConnection(stream, attempt);
                }
            }
            catch (Exception exception)
            {
                serverError = exception;
            }
        });

        try
        {
            test(port);
            if (!serverTask.Wait(TimeSpan.FromSeconds(5)))
            {
                throw new TimeoutException("Mock Redis server did not finish handling expected connections.");
            }
            if (serverError is not null)
            {
                throw new Exception("Mock Redis server failed.", serverError);
            }
        }
        finally
        {
            listener.Stop();
        }
    }

    private static string[]? ReadRespCommand(NetworkStream stream)
    {
        string? header = ReadCrLfLine(stream);
        if (header is null || !header.StartsWith('*'))
        {
            return null;
        }
        int count = int.Parse(header[1..], CultureInfo.InvariantCulture);
        string[] args = new string[count];
        for (int i = 0; i < count; i++)
        {
            string? lengthLine = ReadCrLfLine(stream);
            if (lengthLine is null || !lengthLine.StartsWith('$'))
            {
                return null;
            }
            int byteLength = int.Parse(lengthLine[1..], CultureInfo.InvariantCulture);
            byte[] payload = new byte[byteLength + 2];
            int offset = 0;
            while (offset < payload.Length)
            {
                int read = stream.Read(payload, offset, payload.Length - offset);
                if (read == 0)
                {
                    return null;
                }
                offset += read;
            }
            if (payload[^2] != (byte)'\r' || payload[^1] != (byte)'\n')
            {
                return null;
            }
            args[i] = Encoding.UTF8.GetString(payload, 0, byteLength);
        }
        return args;
    }

    private static string? ReadCrLfLine(NetworkStream stream)
    {
        List<byte> bytes = [];
        while (true)
        {
            int next = stream.ReadByte();
            if (next == -1)
            {
                return null;
            }
            bytes.Add((byte)next);
            if (bytes.Count >= 2 && bytes[^2] == (byte)'\r' && bytes[^1] == (byte)'\n')
            {
                return Encoding.UTF8.GetString(bytes.ToArray(), 0, bytes.Count - 2);
            }
        }
    }

    private static void WriteAscii(NetworkStream stream, string text)
    {
        byte[] bytes = Encoding.ASCII.GetBytes(text);
        stream.Write(bytes, 0, bytes.Length);
        stream.Flush();
    }

    private static Process CreateTestChildProcess(int delayMs, int exitCode)
    {
        ProcessStartInfo startInfo;
        if (OperatingSystem.IsWindows())
        {
            startInfo = new ProcessStartInfo("powershell.exe")
            {
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            startInfo.ArgumentList.Add("-NoProfile");
            startInfo.ArgumentList.Add("-NonInteractive");
            startInfo.ArgumentList.Add("-Command");
            startInfo.ArgumentList.Add($"Start-Sleep -Milliseconds {delayMs}; exit {exitCode}");
        }
        else
        {
            string delaySeconds = (delayMs / 1000.0).ToString("0.###", CultureInfo.InvariantCulture);
            startInfo = new ProcessStartInfo("/bin/sh")
            {
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            startInfo.ArgumentList.Add("-c");
            startInfo.ArgumentList.Add($"sleep {delaySeconds}; exit {exitCode}");
        }

        return new Process
        {
            StartInfo = startInfo,
            EnableRaisingEvents = true,
        };
    }

    private static void Reject(string root, string message, string? secret = null)
    {
        try { RedisConfiguration.Load(root); }
        catch (InvalidOperationException exception)
        {
            if (!exception.Message.Contains(message, StringComparison.OrdinalIgnoreCase)) throw;
            if (secret is not null && exception.ToString().Contains(secret, StringComparison.Ordinal))
                throw new Exception("Error disclosed a credential.");
            return;
        }
        throw new Exception("Invalid configuration was accepted.");
    }
}
