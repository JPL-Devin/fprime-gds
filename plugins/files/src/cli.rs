//! `fgds files`: the file routes of a running GDS from the command line.

use fgds_client::{Client, ClientError};
use fgds_core::clap::{Arg, ArgAction, ArgMatches, Command};
use fgds_core::kinds::{self, EventBody};
use fgds_core::serde_json::Value;
use fgds_core::{CliEnv, Error, Result, Subcommand};
use std::process::ExitCode;
use std::time::Duration;

pub(crate) struct Files;

impl Subcommand for Files {
    fn command(&self) -> Command {
        Command::new("files")
            .about("File uplink and downlink of a running GDS")
            .subcommand_required(true)
            .arg(
                Arg::new("url")
                    .long("url")
                    .global(true)
                    .value_name("URL")
                    .help("Address of the running GDS [default: the configured --bind]"),
            )
            .subcommand(
                Command::new("upload")
                    .about("Uplink a file and wait for the flight software to confirm it, as `fprime-cli file-uplink`")
                    .arg(Arg::new("file").required(true).help("File on this machine"))
                    .arg(Arg::new("destination").short('d').long("destination").help("Path on the spacecraft"))
                    .args(wait_args()),
            )
            .subcommand(Command::new("queue").about("Show the uplink queue"))
            .subcommand(Command::new("pause").about("Pause the uplink queue; the file being sent is canceled"))
            .subcommand(Command::new("resume").about("Resume the uplink queue"))
            .subcommand(
                Command::new("cancel")
                    .about("Cancel the file being sent or remove a queued file")
                    .arg(Arg::new("id").required(true).help("Identifier shown by `queue`")),
            )
            .subcommand(Command::new("list").about("List the downlinks of this run and the downlinked files"))
            .subcommand(
                Command::new("download")
                    .about("Copy a downlinked file to this machine")
                    .arg(Arg::new("name").required(true).help("Name shown by `list`"))
                    .arg(Arg::new("output").short('o').long("output").help("Where to write it (default: the name)")),
            )
    }

    fn honours(&self) -> &'static [&'static str] {
        &["bind"]
    }

    fn run(&self, args: &ArgMatches, env: &CliEnv) -> Result<ExitCode> {
        let api = client(args, env)?;
        let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build().map_err(Error::Io)?;
        runtime.block_on(run(args, &api))
    }
}

/// The waiting options of `fprime-cli file-uplink`.
fn wait_args() -> [Arg; 2] {
    [
        Arg::new("timeout")
            .short('t')
            .long("timeout")
            .value_name("SECONDS")
            .value_parser(fgds_core::clap::value_parser!(f64))
            .default_value("60")
            .help("Maximum time to wait for the uplink to complete"),
        Arg::new("no-wait")
            .long("no-wait")
            .action(ArgAction::SetTrue)
            .help("Queue the file for uplink and return at once"),
    ]
}

/// `fgds file-uplink`: `files upload` with the destination as second argument.
pub(crate) struct FileUplink;

impl Subcommand for FileUplink {
    fn command(&self) -> Command {
        Command::new("file-uplink")
            .about("Uplink a file through a running GDS and wait for the flight software to confirm it")
            .arg(
                Arg::new("url")
                    .long("url")
                    .value_name("URL")
                    .help("Address of the running GDS [default: the configured --bind]"),
            )
            .arg(Arg::new("file").value_name("file-path").required(true).help("Path to the local file to uplink"))
            .arg(Arg::new("destination").help("Destination path on the spacecraft"))
            .args(wait_args())
            .arg(
                Arg::new("file-uplink-chunk-size")
                    .long("file-uplink-chunk-size")
                    .value_name("BYTES")
                    .value_parser(fgds_core::clap::value_parser!(u16).range(1..))
                    .help("Bytes of file data per packet of this uplink [default: the one of the running GDS]"),
            )
            .arg(
                Arg::new("file-uplink-cooldown")
                    .long("file-uplink-cooldown")
                    .value_name("SECONDS")
                    .value_parser(fgds_core::clap::value_parser!(f64))
                    .help("Seconds between two packets of this uplink [default: the one of the running GDS]"),
            )
    }

    fn honours(&self) -> &'static [&'static str] {
        &["bind"]
    }

    fn run(&self, args: &ArgMatches, env: &CliEnv) -> Result<ExitCode> {
        let api = client(args, env)?;
        let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build().map_err(Error::Io)?;
        runtime.block_on(upload(args, &api))
    }
}

/// The GDS at `--url` when given, the configured one otherwise.
fn client(args: &ArgMatches, env: &CliEnv) -> Result<Client> {
    let base = match args.get_one::<String>("url") {
        Some(url) => fgds_client::base_url(url),
        None => (env.client)()?.base_url,
    };
    Ok(Client::new(base, "fgds-cli".into()))
}

/// The message of an error answer of the GDS; any other failure ends the subcommand.
fn refusal(error: ClientError) -> Result<String> {
    match error {
        ClientError::Status { message, .. } => Ok(message),
        other => Err(other.into()),
    }
}

/// Flight events that end the wait of `fprime-cli file-uplink` with a failure.
const FLIGHT_FAILURES: [&str; 7] = [
    "FileOpenError",
    "FileWriteError",
    "PacketOutOfBounds",
    "PacketOutOfOrder",
    "UplinkCanceled",
    "DecodeError",
    "InvalidReceiveMode",
];

/// What `fprime-cli file-uplink` does and prints: queue the file, wait until every packet is
/// sent, then for the event of the flight software that confirms or refuses the file.
async fn upload(args: &ArgMatches, api: &Client) -> Result<ExitCode> {
    let file = std::path::Path::new(text(args, "file"));
    if !file.is_file() {
        fgds_core::out!("Error: File not found at {}", file.display());
        return Ok(ExitCode::FAILURE);
    }
    let content = std::fs::read(file).map_err(|e| Error::Invalid(format!("{}: {e}", file.display())))?;
    let name = file.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
    // Read before the file is queued: the events of this uplink come after it.
    let cursor = api.get("/cursor", &[]).await?;
    let mut after = cursor["seq"].as_str().unwrap_or("0").to_string();
    let seconds = args.get_one::<f64>("timeout").copied().unwrap_or(60.0);
    let deadline = tokio::time::Instant::now() + Duration::try_from_secs_f64(seconds).unwrap_or(Duration::ZERO);

    // Only the name goes to the GDS: the source path of the start packet is that name in its uplink directory.
    let mut query = vec![("name", name.clone())];
    // Refused here as the GDS refuses it, before the file is sent to it.
    let Some(destination) = args.get_one::<String>("destination") else {
        fgds_core::out!("Error: no destination on the spacecraft is given for {name}");
        return Ok(ExitCode::FAILURE);
    };
    query.push(("destination", destination.clone()));
    if let Some(chunk) = args.try_get_one::<u16>("file-uplink-chunk-size").ok().flatten() {
        query.push(("chunk", chunk.to_string()));
    }
    if let Some(cooldown) = args.try_get_one::<f64>("file-uplink-cooldown").ok().flatten() {
        if !(cooldown.is_finite() && *cooldown >= 0.0) {
            fgds_core::out!("Error starting file uplink: --file-uplink-cooldown: a number of seconds, not negative");
            return Ok(ExitCode::FAILURE);
        }
        query.push(("cooldown", cooldown.to_string()));
    }
    let query: Vec<_> = query.iter().map(|(name, value)| (*name, value.as_str())).collect();
    let json = match api.post_bytes("/files/uplink", &query, content).await {
        Ok(json) => json,
        Err(error) => {
            fgds_core::out!("Error starting file uplink: {}", refusal(error)?);
            return Ok(ExitCode::FAILURE);
        }
    };
    // The path that is sent.
    let shown = json["destination"].as_str().unwrap_or_default().to_string();
    fgds_core::out!("Queued '{}' for uplink to '{shown}'", file.display());
    if let Some(notice) = json["notice"].as_str() {
        fgds_core::out!("Note: {notice}");
    }
    if args.get_flag("no-wait") {
        return Ok(ExitCode::SUCCESS);
    }

    let id = json["id"].as_str().unwrap_or_default().to_string();
    let mut last = None;
    loop {
        if tokio::time::Instant::now() >= deadline {
            fgds_core::out!("Error: uplink of '{name}' did not complete within {seconds:?} seconds");
            return Ok(ExitCode::FAILURE);
        }
        let queue = api.get("/files/uplink", &[]).await?;
        let Some(entry) = queue["files"].as_array().into_iter().flatten().find(|t| t["id"] == id.as_str()) else {
            fgds_core::out!("Error: '{name}' is no longer tracked by the uplinker");
            return Ok(ExitCode::FAILURE);
        };
        let percent = entry["done"].as_u64().unwrap_or(0) * 100 / entry["size"].as_u64().unwrap_or(0).max(1);
        match entry["state"].as_str().unwrap_or_default() {
            "transferring" if last != Some(percent) => {
                fgds_core::out!("Uplinking '{name}': {percent}%");
                last = Some(percent);
            }
            "finished" => {
                fgds_core::out!(
                    "All uplink packets sent for '{name}' to '{}'",
                    entry["destination"].as_str().unwrap_or("-")
                );
                break;
            }
            // Every packet is sent and the flight software said nothing about the file.
            "sent" => {
                fgds_core::out!("Error: no 'FileReceived' event received for '{name}'; uplink unconfirmed");
                return Ok(ExitCode::FAILURE);
            }
            state @ ("failed" | "canceled") => {
                match entry["reason"].as_str() {
                    Some(reason) => fgds_core::out!("Uplink of '{name}' {state}: {}", fgds_core::visible(reason)),
                    None => fgds_core::out!("Uplink of '{name}' {state}"),
                }
                return Ok(ExitCode::FAILURE);
            }
            _ => {}
        }
        tokio::time::sleep(Duration::from_millis(250)).await;
    }

    let ends = |record: &Value, names: &[&str]| {
        let name = kinds::read::<EventBody>(&record["body"]).name;
        names.iter().any(|n| name.ends_with(&format!(".{n}")))
    };
    // At least one second is given to the event, as `fprime-cli` does.
    let deadline = deadline.max(tokio::time::Instant::now() + Duration::from_secs(1));
    loop {
        let page = api.get("/records", &[("kind", kinds::EVENT), ("after_seq", &after)]).await?;
        for record in page["records"].as_array().into_iter().flatten() {
            let line = || fgds_core::visible(&fgds_core::event_line(record)).into_owned();
            if ends(record, &["FileReceived"]) {
                fgds_core::out!("Flight software confirmed receipt: {}", line());
                return Ok(ExitCode::SUCCESS);
            }
            if ends(record, &FLIGHT_FAILURES) {
                fgds_core::out!("Uplink failed on the flight side: {}", line());
                return Ok(ExitCode::FAILURE);
            }
            after = record["seq"].as_str().unwrap_or(&after).to_string();
        }
        match page["next"].as_str() {
            Some(next) => after = next.to_string(),
            None if tokio::time::Instant::now() >= deadline => break,
            None => tokio::time::sleep(Duration::from_millis(100)).await,
        }
    }
    fgds_core::out!("Error: no 'FileReceived' event received before the timeout; uplink unconfirmed");
    Ok(ExitCode::FAILURE)
}

/// Writes a downlinked file where `download` is told to.
fn save(args: &ArgMatches, body: &[u8]) -> Result<ExitCode> {
    // The output is a path of this machine chosen by the operator; the default is a base name.
    let default = crate::base_name(text(args, "name")).map_err(Error::Invalid)?;
    let output = args.get_one::<String>("output").map_or(default, String::as_str);
    std::fs::write(output, body).map_err(|e| Error::Invalid(format!("{output}: {e}")))?;
    fgds_core::out!("{output}: {} bytes", body.len());
    Ok(ExitCode::SUCCESS)
}

fn text<'a>(args: &'a ArgMatches, name: &str) -> &'a str {
    args.get_one::<String>(name).map(String::as_str).unwrap_or_default()
}

/// Percent-encode a path segment or a query value.
fn encode(value: &str) -> String {
    value
        .bytes()
        .map(|b| {
            if b.is_ascii_alphanumeric() || b"._-~".contains(&b) {
                (b as char).to_string()
            } else {
                format!("%{b:02X}")
            }
        })
        .collect()
}

async fn run(args: &ArgMatches, api: &Client) -> Result<ExitCode> {
    let (name, sub) = args.subcommand().expect("a subcommand is required");
    if name == "upload" {
        return upload(sub, api).await;
    }
    let none = Vec::new;
    let answer = match name {
        "queue" => api.get("/files/uplink", &[]).await,
        "pause" | "resume" => api.post_bytes(&format!("/files/uplink/{name}"), &[], none()).await,
        "cancel" => api.post_bytes(&format!("/files/uplink/{}/cancel", encode(text(sub, "id"))), &[], none()).await,
        "list" => api.get("/files/downlink", &[]).await,
        "download" => match api.get_bytes(&format!("/files/downlink/{}", encode(text(sub, "name")))).await {
            Ok(body) => return save(sub, &body),
            Err(error) => Err(error),
        },
        _ => unreachable!("clap accepts the subcommands above only"),
    };
    let json = match answer {
        Ok(json) => json,
        Err(error) => {
            fgds_core::err!("error: {}", refusal(error)?);
            return Ok(ExitCode::FAILURE);
        }
    };
    let rows = |list: &Value| {
        for t in list.as_array().into_iter().flatten() {
            let reason = t["reason"].as_str().map(|r| format!(" ({r})")).unwrap_or_default();
            fgds_core::out!(
                "{}  {}  {}/{} bytes  {} -> {}  {}{reason}",
                t["id"].as_str().unwrap_or("-"),
                t["state"].as_str().unwrap_or("-"),
                t["done"],
                t["size"],
                t["source"].as_str().unwrap_or("-"),
                t["destination"].as_str().unwrap_or("-"),
                t["name"].as_str().unwrap_or("-"),
            );
        }
    };
    match name {
        "list" => {
            rows(&json["transfers"]);
            for file in json["files"].as_array().into_iter().flatten() {
                fgds_core::out!("{}  {} bytes", file["name"].as_str().unwrap_or("-"), file["size"]);
            }
        }
        _ => {
            let paused = if json["paused"] == true { "paused" } else { "running" };
            fgds_core::out!("queue: {paused}, link: {}", json["link"].as_str().unwrap_or("-"));
            rows(&json["files"]);
        }
    }
    Ok(ExitCode::SUCCESS)
}
