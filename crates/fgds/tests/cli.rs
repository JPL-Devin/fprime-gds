//! The stock binary's commands that end by themselves; `run` is covered by `scripts/check.sh`.

use std::process::{Command, Output};

const DICTIONARY: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/data/dictionary.json");

fn fgds(args: &[&str], dir: &std::path::Path) -> (Output, String, String) {
    let output = Command::new(env!("CARGO_BIN_EXE_fgds")).args(args).current_dir(dir).output().unwrap();
    let text = |bytes: &[u8]| String::from_utf8_lossy(bytes).into_owned();
    (output.clone(), text(&output.stdout), text(&output.stderr))
}

fn scratch(name: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("fgds-cli-{name}-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn check_prints_what_would_start_and_command_line_wins_over_the_file() {
    let dir = scratch("check");
    let config = format!(
        "dictionary = \"{DICTIONARY}\"\ncomm = \"tcp-client\"\nbind = \"127.0.0.1:1\"\n\
         [plugins.comm-tcp]\naddress = \"10.0.0.1:7\"\n"
    );
    std::fs::write(dir.join("fgds.toml"), config).unwrap();
    let (output, stdout, stderr) = fgds(&["check", "--bind", "127.0.0.1:2"], &dir);
    assert!(output.status.success(), "{stderr}");
    assert!(stderr.contains("configuration: fgds.toml"));
    for line in [
        "2 commands, 2 events, 3 channels",
        "adapter: tcp-client",
        "framing: ccsds-tm-tc > ccsds-space-packet",
        "server: http://127.0.0.1:2",
        "--comm-tcp-address = 10.0.0.1:7",
        "record kinds: raw.discarded, gds.decode_error, gds.unknown_packet, gds.plugin_fault, gds.storage_gap, gds.status, gds.storage_recovered",
    ] {
        assert!(stdout.contains(line), "missing \"{line}\" in:\n{stdout}");
    }
}

#[test]
fn a_plugin_can_be_disabled_in_the_configuration() {
    let dir = scratch("disabled");
    std::fs::write(dir.join("off.toml"), "disabled_plugins = [\"charts\"]\n").unwrap();
    let (output, stdout, _) = fgds(&["check", "--config", "off.toml", "--dictionary", DICTIONARY], &dir);
    assert!(output.status.success());
    assert!(!stdout.contains("charts 0.1.0") && stdout.contains("channels 0.1.0"));
}

#[test]
fn disabling_a_plugin_that_another_needs_is_refused_naming_both() {
    let dir = scratch("needed");
    std::fs::write(dir.join("off.toml"), "disabled_plugins = [\"events\"]\n").unwrap();
    let (output, _, stderr) = fgds(&["check", "--config", "off.toml", "--dictionary", DICTIONARY], &dir);
    assert!(!output.status.success());
    assert!(
        stderr.contains("plugin \"online\" requires record kind \"fprime.event\", which no plugin registers"),
        "{stderr}"
    );
    // With every plugin that needs it disabled as well, the GDS starts.
    std::fs::write(
        dir.join("off.toml"),
        "disabled_plugins = [\"events\", \"files\", \"sequences\", \"online\", \"repl\"]\n",
    )
    .unwrap();
    assert!(fgds(&["check", "--config", "off.toml", "--dictionary", DICTIONARY], &dir).0.status.success());
}

#[test]
fn mistakes_stop_startup_with_a_message() {
    let dir = scratch("mistakes");
    std::fs::write(dir.join("bad.toml"), "colour = 1\n").unwrap();
    std::fs::write(dir.join("bad.json"), "{").unwrap();
    for (args, message) in [
        (&["check"][..], "no dictionary"),
        (&["check", "--dictionary", "nope.json"], "nope.json"),
        (&["check", "--dictionary", "bad.json"], "bad.json"),
        (
            &["check", "--dictionary", DICTIONARY, "--comm", "pigeon"],
            "unknown adapter \"pigeon\"; available: tcp-client, tcp-server",
        ),
        (&["check", "--dictionary", DICTIONARY, "--framing", "x"], "unknown framing profile \"x\""),
        (&["check", "--config", "bad.toml"], "colour"),
        (&["check", "--config", "missing.toml"], "missing.toml"),
    ] {
        let (output, _, stderr) = fgds(args, &dir);
        assert!(!output.status.success(), "{args:?}");
        assert!(stderr.contains(message), "{args:?}: {stderr}");
    }
}

#[test]
fn a_refused_option_of_run_leaves_no_run_directory() {
    let dir = scratch("refused");
    for options in [
        &["--bind", "1.2.3.4:99999"][..],
        &["--comm", "pigeon"],
        &["--framing", "x"],
        &["--comm-tcp-address", "nonsense"],
        &["--framing", "ccsds", "--framing-ccsds-vcid", "abc"],
        &["--framing", "ccsds", "--framing-ccsds-frame-size", "3"],
        &["--data-products-max-bytes", "abc"],
    ] {
        let (output, _, stderr) = fgds(&[&["run", "--dictionary", DICTIONARY], options].concat(), &dir);
        assert!(!output.status.success(), "{options:?}");
        assert!(stderr.contains("error: configuration:"), "{options:?}: {stderr}");
        assert!(!dir.join("logs").exists(), "{options:?} left a run directory");
    }
}

/// SEC-11: an address that is not a loopback one is said at start and in `/status`; the default is not.
#[test]
fn a_bind_address_other_machines_reach_is_warned_about_at_start_and_in_the_status() {
    use std::io::{BufRead, BufReader, Read, Write};
    for (bind, warned) in [("0.0.0.0:0", true), ("127.0.0.1:0", false)] {
        let dir = scratch(if warned { "exposed" } else { "loopback" });
        let mut server = Command::new(env!("CARGO_BIN_EXE_fgds"))
            .args(["run", "--dictionary", DICTIONARY, "--storage", "memory", "--comm-tcp-address", "127.0.0.1:0"])
            .args(["--bind", bind])
            .current_dir(&dir)
            .stderr(std::process::Stdio::piped())
            .spawn()
            .unwrap();
        let mut lines = BufReader::new(server.stderr.take().unwrap()).lines().map(Result::unwrap);
        let listening = lines.find(|line| line.starts_with("listening on http://")).expect("the server started");
        let port = listening.rsplit(':').next().unwrap().split(' ').next().unwrap().to_string();
        let mut connection = std::net::TcpStream::connect(format!("127.0.0.1:{port}")).unwrap();
        let request = format!("GET /api/v1/status HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
        connection.write_all(request.as_bytes()).unwrap();
        let mut status = String::new();
        connection.read_to_string(&mut status).unwrap();
        server.kill().unwrap();
        server.wait().unwrap();
        let said: Vec<String> = lines.filter(|line| line.contains("no sign-in")).collect();
        assert_eq!((said.len() == 1, status.contains("no sign-in")), (warned, warned), "{said:?}\n{status}");
        if warned {
            assert!(said[0].contains(&format!("--bind 0.0.0.0:{port}")) && said[0].contains("command the spacecraft"));
        }
    }
}

/// C-03: a time no clock can wait is a usage error as any other, not a panic.
#[test]
fn a_timeout_too_long_to_wait_is_refused_with_a_message() {
    let dir = scratch("timeout");
    for subcommand in ["events", "channels"] {
        // `1e19` is a duration, but not one that can be added to now.
        for timeout in ["1e300", "1e19"] {
            let (output, _, stderr) = fgds(&[subcommand, "--dictionary", DICTIONARY, "--timeout", timeout], &dir);
            assert_eq!(output.status.code(), Some(1), "{stderr}");
            assert!(
                stderr.contains("--timeout: 1") && stderr.contains("is not between 0 and 1000000000 seconds"),
                "{stderr}"
            );
            assert!(!stderr.contains("panicked"), "{stderr}");
        }
    }
}
