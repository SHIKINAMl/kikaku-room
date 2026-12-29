// 録音係。/voice/rec-番号/job.json の指示に従って通話に入り、同意した人の声だけをファイルに残す。
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { Client, GatewayIntentBits } from "discord.js";
import { EndBehaviorType, entersState, joinVoiceChannel, VoiceConnectionStatus } from "@discordjs/voice";
import { Speech } from "./audio.mjs";

const ROOT = process.env.VOICE_DIR ?? "/voice";
const LONGEST = 4 * 3600 * 1000; // 止め忘れても、4時間で終える
const active = new Map();

const client = new Client({ intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates] });

function readJob(folder) {
  try {
    return JSON.parse(readFileSync(`${folder}/job.json`, "utf8"));
  } catch {
    return null;
  }
}

async function start(folder, job) {
  const rec = { began: Date.now(), speaking: new Map() };
  active.set(folder, rec);
  const guild = await client.guilds.fetch(job.guild);
  const connection = joinVoiceChannel({ guildId: job.guild, channelId: job.channel, adapterCreator: guild.voiceAdapterCreator, selfDeaf: false, selfMute: true });
  rec.connection = connection;
  await entersState(connection, VoiceConnectionStatus.Ready, 30_000);
  connection.on(VoiceConnectionStatus.Disconnected, async () => {
    try {
      await Promise.race([entersState(connection, VoiceConnectionStatus.Signalling, 5_000), entersState(connection, VoiceConnectionStatus.Connecting, 5_000)]);
    } catch {
      finish(folder, "通話から切れました。ここまでの録音を文字にします。");
    }
  });
  connection.receiver.speaking.on("start", (user) => {
    // 話し始めるたびに指示を読み直し、同意した人だけを受け取る
    if (rec.speaking.has(user) || !readJob(folder)?.people?.[user] || !active.has(folder)) return;
    const speech = new Speech(folder, user, Date.now() - rec.began);
    const stream = connection.receiver.subscribe(user, { end: { behavior: EndBehaviorType.AfterSilence, duration: 1000 } });
    const close = () => {
      if (rec.speaking.delete(user)) speech.end();
    };
    rec.speaking.set(user, close);
    stream.on("data", (packet) => rec.speaking.has(user) && speech.write(packet));
    stream.once("end", close);
    stream.once("error", (e) => {
      console.warn("受信に失敗:", e.message);
      close();
    });
  });
  console.log("録音を始めました", folder);
}

function finish(folder, problem) {
  const rec = active.get(folder);
  if (!rec) return;
  active.delete(folder);
  for (const close of [...rec.speaking.values()]) close();
  if (rec.connection && rec.connection.state.status !== VoiceConnectionStatus.Destroyed) rec.connection.destroy();
  if (problem) writeFileSync(`${folder}/error.txt`, problem);
  writeFileSync(`${folder}/done`, "");
  console.log("録音を終えました", folder, problem ?? "");
}

function look() {
  for (const name of readdirSync(ROOT)) {
    const folder = `${ROOT}/${name}`;
    if (!/^rec-\d+$/.test(name) || existsSync(`${folder}/done`)) continue;
    const job = readJob(folder);
    if (!job) continue;
    if (active.has(folder)) {
      if (job.stop || Date.now() - active.get(folder).began > LONGEST) finish(folder);
    } else if (job.stop || readdirSync(folder).some((f) => f.endsWith(".pcm"))) {
      // 録音の途中でこの係が落ちていた。続きからは録れないので、ある分だけ渡す
      active.set(folder, { speaking: new Map() });
      finish(folder, job.stop ? undefined : "録音係が再起動しました。ここまでの録音を文字にします。もう一度「録音する」を押すと続きを録れます。");
    } else {
      start(folder, job).catch((e) => finish(folder, `通話に入れませんでした（${e.message}）`));
    }
  }
}

client.once("clientReady", () => {
  console.log("録音係が待っています");
  setInterval(look, 2000);
});
for (const sign of ["SIGINT", "SIGTERM"]) {
  process.on(sign, () => {
    for (const folder of [...active.keys()]) finish(folder, "録音係が止まりました。ここまでの録音を文字にします。");
    process.exit(0);
  });
}
if (!process.env.DISCORD_TOKEN) throw new Error("DISCORD_TOKEN がありません");
await client.login(process.env.DISCORD_TOKEN);
