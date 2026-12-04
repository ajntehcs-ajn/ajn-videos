import { useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  Animated,
  Easing,
  FlatList,
  Image,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { StatusBar } from 'expo-status-bar';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import AsyncStorage from '@react-native-async-storage/async-storage';
import * as Clipboard from 'expo-clipboard';
import * as FileSystem from 'expo-file-system/legacy';
import * as MediaLibrary from 'expo-media-library/legacy';
import * as Sharing from 'expo-sharing';

import {
  api,
  authHeaders,
  DEFAULT_API_KEY,
  DEFAULT_SERVER_URL,
  formatBytes,
  formatDuration,
  JobFile,
  Option,
  Settings,
  VideoInfo,
} from './src/api';

const ALBUM = 'Video Downloader';
const C = {
  bg: '#0E0F13',
  card: '#181A21',
  line: '#262935',
  text: '#F2F3F7',
  dim: '#8C90A0',
  accent: '#FF3D57',
  ok: '#2FD08A',
};

type HistoryItem = { title: string; site: string | null; label: string; at: number; savedTo: string };
type Phase =
  | { kind: 'idle' }
  | { kind: 'server'; progress: number; stage: string }
  | { kind: 'phone'; progress: number }
  | { kind: 'saving' }
  | { kind: 'done'; message: string };

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function fileSafe(name: string) {
  const ext = name.match(/\.[a-z0-9]{2,4}$/i)?.[0] ?? '.mp4';
  const stem = name
    .slice(0, name.length - ext.length)
    .replace(/[^\w\- ]+/g, '')
    .trim()
    .replace(/\s+/g, '_')
    .slice(0, 60);
  return `${stem || 'video'}_${Date.now()}${ext}`;
}

export default function App() {
  return (
    <SafeAreaProvider>
      <Main />
    </SafeAreaProvider>
  );
}

function Main() {
  const [settings, setSettings] = useState<Settings>({ serverUrl: DEFAULT_SERVER_URL, apiKey: DEFAULT_API_KEY });
  const [link, setLink] = useState('');
  const [loading, setLoading] = useState(false);
  const [info, setInfo] = useState<VideoInfo | null>(null);
  const [option, setOption] = useState<Option | null>(null);
  const [picked, setPicked] = useState<number[]>([]); // photo posts / web pages: chosen items
  const [phase, setPhase] = useState<Phase>({ kind: 'idle' });
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [showSettings, setShowSettings] = useState(false);
  const cancelled = useRef(false);

  useEffect(() => {
    (async () => {
      const s = await AsyncStorage.getItem('settings');
      if (s) setSettings({ ...settings, ...JSON.parse(s) });
      const h = await AsyncStorage.getItem('history');
      if (h) setHistory(JSON.parse(h));
    })();
  }, []);

  const busy = phase.kind === 'server' || phase.kind === 'phone' || phase.kind === 'saving';

  async function paste() {
    const text = await Clipboard.getStringAsync();
    if (text) {
      setLink(text.trim());
      fetchInfo(text.trim());
    }
  }

  async function fetchInfo(url = link) {
    if (!url.trim()) return;
    setLoading(true);
    setInfo(null);
    setOption(null);
    setPhase({ kind: 'idle' });
    try {
      const data = await api.resolve(settings, url.trim());
      setInfo(data);
      setPicked((data.media ?? []).map((m) => m.i));
      setOption(data.options.find((o) => o.kind === 'video' && (o.p ?? o.height ?? 0) <= 1080) ?? data.options[0] ?? null);
    } catch (e: any) {
      Alert.alert('Nothing to download', e.message);
    } finally {
      setLoading(false);
    }
  }

  async function download() {
    if (!info || !option) return;
    const media = info.media ?? [];
    const isMedia = option.id === 'media';
    if (isMedia && media.length > 1 && picked.length === 0) {
      Alert.alert('Nothing selected', 'Tap the photos/videos you want first.');
      return;
    }
    cancelled.current = false;
    try {
      // 1. Let the server fetch (and merge) the chosen quality / the chosen photos.
      setPhase({ kind: 'server', progress: 0, stage: 'Preparing' });
      const pick = isMedia && picked.length < media.length ? picked : undefined;
      let job = await api.startJob(settings, info.url, option.id, pick);
      while (job.status === 'queued' || job.status === 'running') {
        if (cancelled.current) throw new Error('cancelled');
        await sleep(1000);
        job = await api.job(settings, job.id);
        setPhase({
          kind: 'server',
          progress: job.progress ?? 0,
          stage:
            job.stage === 'processing'
              ? 'Merging video and audio'
              : job.items && job.items > 1
                ? `Fetching ${job.item ?? 1} of ${job.items}`
                : 'Fetching from ' + (info.site ?? 'site'),
        });
      }
      if (job.status === 'error') throw new Error(job.error || 'Download failed on the server');

      // 2. Download each finished file to the phone, 3. save it to the gallery.
      const files: JobFile[] = job.files?.length
        ? job.files
        : [{ name: job.filename || `video.${option.ext}`, size: job.size || 0, mime: '', kind: option.kind }];
      let saved = 0;
      let where = '';
      for (let i = 0; i < files.length; i++) {
        const f = files[i];
        const local = FileSystem.cacheDirectory + fileSafe(f.name);
        setPhase({ kind: 'phone', progress: (i / files.length) * 100 });
        const task = FileSystem.createDownloadResumable(
          api.fileUrl(settings, job.id, i),
          local,
          { headers: authHeaders(settings) },
          (p) => {
            const total = p.totalBytesExpectedToWrite > 0 ? p.totalBytesExpectedToWrite : f.size || 0;
            if (total)
              setPhase({ kind: 'phone', progress: Math.min(100, ((i + p.totalBytesWritten / total) / files.length) * 100) });
          },
        );
        const res = await task.downloadAsync();
        if (!res || res.status !== 200) throw new Error(`Transfer failed (${res?.status ?? 'no response'})`);
        setPhase({ kind: 'saving' });
        where = await saveFile(res.uri, f.kind);
        saved++;
      }
      const nImg = files.filter((f) => f.kind === 'image').length;
      const savedTo =
        saved > 1
          ? `Saved ${saved} files (${nImg} photo${nImg === 1 ? '' : 's'}, ${saved - nImg} video${saved - nImg === 1 ? '' : 's'}) to Gallery`
          : where;
      const label = isMedia ? (saved > 1 ? `${saved} items` : files[0].kind === 'image' ? 'Photo' : 'Video') : option.label;
      const item: HistoryItem = { title: info.title, site: info.site, label, at: Date.now(), savedTo };
      const next = [item, ...history].slice(0, 30);
      setHistory(next);
      AsyncStorage.setItem('history', JSON.stringify(next));
      setPhase({ kind: 'done', message: savedTo });
    } catch (e: any) {
      setPhase({ kind: 'idle' });
      if (e.message !== 'cancelled') Alert.alert('Download failed', e.message);
    }
  }

  async function saveFile(uri: string, kind: 'video' | 'audio' | 'image'): Promise<string> {
    const canGallery = kind !== 'audio' || Platform.OS === 'android';
    if (canGallery) {
      const perm = await MediaLibrary.requestPermissionsAsync(
        true,
        kind === 'audio' ? ['audio'] : kind === 'image' ? ['photo'] : ['video'],
      );
      if (perm.granted) {
        const asset = await MediaLibrary.createAssetAsync(uri);
        let inAlbum = false;
        if (Platform.OS === 'ios') {
          // iOS: also file it under its own album. (On Android, moving files into an
          // album asks the user each time, so they stay in the default folder.)
          try {
            const album = await MediaLibrary.getAlbumAsync(ALBUM);
            if (album) await MediaLibrary.addAssetsToAlbumAsync([asset], album, false);
            else await MediaLibrary.createAlbumAsync(ALBUM, asset, false);
            inAlbum = true;
          } catch {
            // Album is a nice-to-have; the file is already in the gallery.
          }
        }
        await FileSystem.deleteAsync(uri, { idempotent: true });
        const where = kind === 'audio' ? 'Music' : 'Gallery';
        return inAlbum ? `Saved to ${where} › ${ALBUM}` : `Saved to ${where}`;
      }
    }
    // iOS audio, or gallery permission refused: let the user pick (Files, WhatsApp, …).
    if (await Sharing.isAvailableAsync()) {
      await Sharing.shareAsync(uri, { mimeType: kind === 'audio' ? 'audio/mp4' : kind === 'image' ? 'image/*' : 'video/mp4' });
      return 'Shared / saved to Files';
    }
    throw new Error('No permission to save to the gallery.');
  }

  function reset() {
    setLink('');
    setInfo(null);
    setOption(null);
    setPicked([]);
    setPhase({ kind: 'idle' });
  }

  return (
    <SafeAreaView style={s.root} edges={['top', 'left', 'right']}>
      <StatusBar style="light" />
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <ScrollView contentContainerStyle={s.scroll} keyboardShouldPersistTaps="handled">
          <View style={s.header}>
            <View style={{ flex: 1, marginRight: 8 }}>
              <Text style={s.title}>
                Video Downloader <Text style={{ color: C.accent }}>by AJN</Text>
              </Text>
              <Text style={s.subtitle}>Videos & photos · YouTube · Instagram · TikTok · Facebook · X · any website</Text>
            </View>
            <Pressable onPress={() => setShowSettings(true)} hitSlop={12} style={s.gear}>
              <Text style={{ fontSize: 22, color: C.dim }}>⚙︎</Text>
            </Pressable>
          </View>

          <View style={s.inputRow}>
            <TextInput
              style={s.input}
              placeholder="Paste a video, photo or page link"
              placeholderTextColor={C.dim}
              value={link}
              onChangeText={setLink}
              autoCapitalize="none"
              autoCorrect={false}
              keyboardType="url"
              returnKeyType="go"
              onSubmitEditing={() => fetchInfo()}
              editable={!busy}
            />
            {link ? (
              <Pressable onPress={reset} style={s.clear} hitSlop={8} disabled={busy}>
                <Text style={{ color: C.dim, fontSize: 18 }}>✕</Text>
              </Pressable>
            ) : null}
          </View>
          <View style={s.row}>
            <Btn label="Paste" onPress={paste} disabled={busy || loading} secondary />
            <Btn label="Get" onPress={() => fetchInfo()} disabled={!link.trim() || busy || loading} />
          </View>

          {loading && (
            <View style={s.center}>
              <ActivityIndicator color={C.accent} size="large" />
              <Text style={s.dim}>Looking for videos and photos…</Text>
            </View>
          )}

          {info && (
            <View style={s.card}>
              {info.thumbnail ? (
                <Image
                  source={{ uri: api.imageUrl(settings, info.thumbnail) ?? undefined }}
                  style={s.thumb}
                  resizeMode={info.options[0]?.id === 'media' ? 'contain' : 'cover'}
                />
              ) : (
                <View style={[s.thumb, s.center]}>
                  <Text style={s.dim}>No preview</Text>
                </View>
              )}
              <View style={{ padding: 14 }}>
                <Text style={s.videoTitle} numberOfLines={3}>
                  {info.title}
                </Text>
                <Text style={s.dim}>
                  {[info.site, info.uploader, formatDuration(info.duration)].filter(Boolean).join('  ·  ')}
                </Text>

                {info.media && info.media.length > 1 && (
                  <>
                    <View style={s.gridHead}>
                      <Text style={[s.section, { marginBottom: 0 }]}>
                        {picked.length} of {info.media.length} selected
                      </Text>
                      <Pressable
                        disabled={busy}
                        hitSlop={8}
                        onPress={() =>
                          setPicked(picked.length === info.media!.length ? [] : info.media!.map((m) => m.i))
                        }
                      >
                        <Text style={{ color: C.accent, fontWeight: '700', marginTop: 16 }}>
                          {picked.length === info.media.length ? 'Select none' : 'Select all'}
                        </Text>
                      </Pressable>
                    </View>
                    <View style={s.grid}>
                      {info.media.map((m) => {
                        const on = picked.includes(m.i);
                        return (
                          <Pressable
                            key={m.i}
                            disabled={busy}
                            onPress={() =>
                              setPicked(on ? picked.filter((x) => x !== m.i) : [...picked, m.i].sort((a, b) => a - b))
                            }
                            style={[s.tile, on && s.tileOn]}
                          >
                            {m.thumb ? (
                              <Image
                                source={{ uri: api.imageUrl(settings, m.thumb) ?? undefined }}
                                style={s.tileImg}
                                resizeMode="cover"
                              />
                            ) : (
                              <View style={[s.tileImg, { alignItems: 'center', justifyContent: 'center' }]}>
                                <Text style={{ fontSize: 26 }}>🎬</Text>
                              </View>
                            )}
                            {m.kind === 'video' && <Text style={s.tileBadge}>▶ video</Text>}
                            <View style={[s.check, on && s.checkOn]}>
                              <Text style={{ color: '#fff', fontSize: 12, fontWeight: '800' }}>{on ? '✓' : ''}</Text>
                            </View>
                          </Pressable>
                        );
                      })}
                    </View>
                  </>
                )}

                {/* Photo grids: the button below says how many are picked, so no chip row. */}
                <Text style={s.section}>{info.options[0]?.id === 'media' ? 'Download' : 'Quality'}</Text>
                <View style={[s.chips, (info.media?.length ?? 0) > 1 && { display: 'none' }]}>
                  {info.options.map((o) => {
                    const active = option?.id === o.id;
                    return (
                      <Pressable
                        key={o.id}
                        onPress={() => setOption(o)}
                        disabled={busy}
                        style={[s.chip, active && s.chipActive]}
                      >
                        <Text style={[s.chipText, active && { color: '#fff' }]}>{o.label}</Text>
                        {o.filesize ? <Text style={s.chipSize}>{formatBytes(o.filesize)}</Text> : null}
                      </Pressable>
                    );
                  })}
                </View>

                <Progress phase={phase} />

                {busy ? (
                  phase.kind === 'server' ? (
                    <Btn label="Cancel" secondary onPress={() => (cancelled.current = true)} />
                  ) : null
                ) : (
                  <Btn
                    label={
                      phase.kind === 'done'
                        ? 'Download again'
                        : option?.id === 'media' && (info.media?.length ?? 0) > 1
                          ? `Download ${picked.length} selected`
                          : `Download ${option?.label ?? ''}`
                    }
                    onPress={download}
                    disabled={!option || (option.id === 'media' && (info.media?.length ?? 0) > 1 && !picked.length)}
                  />
                )}
              </View>
            </View>
          )}

          {history.length > 0 && (
            <>
              <Text style={[s.section, { marginTop: 26 }]}>Recent downloads</Text>
              <FlatList
                scrollEnabled={false}
                data={history}
                keyExtractor={(h) => String(h.at)}
                renderItem={({ item }) => (
                  <View style={s.historyRow}>
                    <Text style={s.historyTitle} numberOfLines={1}>
                      {item.title}
                    </Text>
                    <Text style={s.dim}>
                      {[item.site, item.label, new Date(item.at).toLocaleDateString()].filter(Boolean).join(' · ')}
                    </Text>
                  </View>
                )}
              />
            </>
          )}

          <Text style={s.footer}>Only download videos and photos you own or have permission to save.</Text>
        </ScrollView>
      </KeyboardAvoidingView>

      <SettingsModal
        visible={showSettings}
        settings={settings}
        onClose={() => setShowSettings(false)}
        onSave={(next) => {
          setSettings(next);
          AsyncStorage.setItem('settings', JSON.stringify(next));
          setShowSettings(false);
        }}
      />
    </SafeAreaView>
  );
}

function Progress({ phase }: { phase: Phase }) {
  if (phase.kind === 'idle') return null;
  if (phase.kind === 'done')
    return (
      <View style={s.doneBox}>
        <Text style={{ color: C.ok, fontWeight: '700' }}>✓ {phase.message}</Text>
      </View>
    );
  const pct = phase.kind === 'saving' ? 100 : phase.progress;
  const label =
    phase.kind === 'server'
      ? `${phase.stage}… ${Math.round(pct)}%`
      : phase.kind === 'phone'
        ? `Downloading to phone… ${Math.round(pct)}%`
        : 'Saving…';
  return (
    <View style={{ marginVertical: 14 }}>
      <Text style={[s.dim, { marginBottom: 6 }]}>{label}</Text>
      <View style={s.bar}>
        <View style={[s.barFill, { width: `${Math.max(3, pct)}%` }]} />
      </View>
    </View>
  );
}

function SettingsModal(props: {
  visible: boolean;
  settings: Settings;
  onClose: () => void;
  onSave: (s: Settings) => void;
}) {
  const [draft, setDraft] = useState(props.settings);
  const [status, setStatus] = useState('');
  useEffect(() => {
    if (props.visible) {
      setDraft(props.settings);
      setStatus('');
    }
  }, [props.visible]);

  async function test() {
    setStatus('Testing…');
    try {
      const h = await api.health(draft);
      setStatus(`✓ Connected (yt-dlp ${h.yt_dlp}${h.ffmpeg ? ', ffmpeg ok' : ', ffmpeg MISSING'})`);
    } catch (e: any) {
      setStatus('✕ ' + e.message);
    }
  }

  return (
    <Modal visible={props.visible} animationType="slide" transparent onRequestClose={props.onClose}>
      <View style={s.modalWrap}>
        <View style={s.modal}>
          <Text style={s.videoTitle}>Server</Text>
          <Text style={[s.dim, { marginBottom: 12 }]}>
            The downloader server. Default: https://ajnsapp.izonemax.com (your PC through Cloudflare Tunnel, works
            on any network). On home Wi-Fi you can also use http://192.168.0.231:8000.
          </Text>
          <Text style={s.label}>Server URL</Text>
          <TextInput
            style={s.input}
            value={draft.serverUrl}
            onChangeText={(serverUrl) => setDraft({ ...draft, serverUrl })}
            autoCapitalize="none"
            autoCorrect={false}
            keyboardType="url"
          />
          <Text style={s.label}>API key (optional)</Text>
          <TextInput
            style={s.input}
            value={draft.apiKey}
            onChangeText={(apiKey) => setDraft({ ...draft, apiKey })}
            autoCapitalize="none"
            autoCorrect={false}
            secureTextEntry
            placeholder="Only if the server sets API_KEY"
            placeholderTextColor={C.dim}
          />
          {status ? <Text style={[s.dim, { marginTop: 10 }]}>{status}</Text> : null}
          <View style={[s.row, { marginTop: 16 }]}>
            <Btn label="Test" secondary onPress={test} />
            <Btn label="Save" onPress={() => props.onSave(draft)} />
          </View>
          <Pressable onPress={props.onClose} style={{ alignSelf: 'center', marginTop: 14 }}>
            <Text style={s.dim}>Close</Text>
          </Pressable>
        </View>
      </View>
    </Modal>
  );
}

// Soft white band (brightest in the middle) for the shimmer sweep; no gradient library needed.
const SHINE = Array.from({ length: 20 }, (_, i) => +(0.34 * Math.sin((Math.PI * (i + 0.5)) / 20) ** 2).toFixed(3));

// Shimmer button (Magic UI style): a light band sweeps across the red buttons every
// few seconds, they glow, and every button springs when pressed.
function Btn(props: { label: string; onPress: () => void; disabled?: boolean; secondary?: boolean }) {
  const scale = useRef(new Animated.Value(1)).current;
  const sweep = useRef(new Animated.Value(0)).current;
  const [width, setWidth] = useState(0);
  const shimmer = !props.secondary && !props.disabled;

  useEffect(() => {
    if (!shimmer) return;
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(sweep, { toValue: 1, duration: 1500, easing: Easing.inOut(Easing.quad), useNativeDriver: true }),
        Animated.delay(1300),
        Animated.timing(sweep, { toValue: 0, duration: 0, useNativeDriver: true }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [shimmer, sweep]);

  const spring = (toValue: number) =>
    Animated.spring(scale, { toValue, useNativeDriver: true, speed: 40, bounciness: toValue === 1 ? 12 : 0 }).start();
  const band = Math.max(60, width * 0.4);
  const translateX = sweep.interpolate({ inputRange: [0, 1], outputRange: [-band * 1.6, width + band * 0.6] });

  return (
    <Animated.View style={[s.btnWrap, shimmer && s.btnGlow, { transform: [{ scale }] }]}>
      <Pressable
        onPress={props.onPress}
        onPressIn={() => spring(0.95)}
        onPressOut={() => spring(1)}
        disabled={props.disabled}
        onLayout={(e) => setWidth(e.nativeEvent.layout.width)}
        style={[s.btn, props.secondary ? s.btnSecondary : s.btnPrimary, props.disabled && { opacity: 0.4 }]}
      >
        {shimmer && width > 0 && (
          <Animated.View
            pointerEvents="none"
            style={[s.shine, { width: band, transform: [{ translateX }, { skewX: '-20deg' }] }]}
          >
            {SHINE.map((o, i) => (
              <View key={i} style={{ flex: 1, backgroundColor: `rgba(255,255,255,${o})` }} />
            ))}
          </Animated.View>
        )}
        <Text style={s.btnText}>{props.label}</Text>
      </Pressable>
    </Animated.View>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: C.bg },
  scroll: { padding: 18, paddingBottom: 40 },
  header: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20 },
  title: { color: C.text, fontSize: 26, fontWeight: '800' },
  subtitle: { color: C.dim, fontSize: 12, marginTop: 2 },
  gear: { padding: 6 },
  inputRow: { justifyContent: 'center' },
  input: {
    backgroundColor: C.card,
    borderColor: C.line,
    borderWidth: 1,
    borderRadius: 12,
    color: C.text,
    paddingHorizontal: 14,
    paddingRight: 40,
    paddingVertical: 13,
    fontSize: 15,
  },
  clear: { position: 'absolute', right: 12 },
  row: { flexDirection: 'row', gap: 10, marginTop: 10 },
  btnWrap: { flex: 1, borderRadius: 12 },
  btnGlow: { elevation: 8, shadowColor: '#FF3D57', shadowOpacity: 0.55, shadowRadius: 12, shadowOffset: { width: 0, height: 6 } },
  btn: { borderRadius: 12, paddingVertical: 14, alignItems: 'center', overflow: 'hidden' },
  shine: { position: 'absolute', top: -12, bottom: -12, left: 0, flexDirection: 'row' },
  btnPrimary: { backgroundColor: C.accent },
  btnSecondary: { backgroundColor: C.card, borderWidth: 1, borderColor: C.line },
  btnText: { color: '#fff', fontWeight: '700', fontSize: 15 },
  center: { alignItems: 'center', justifyContent: 'center', padding: 30, gap: 10 },
  card: { backgroundColor: C.card, borderRadius: 16, marginTop: 20, overflow: 'hidden', borderWidth: 1, borderColor: C.line },
  thumb: { width: '100%', aspectRatio: 16 / 9, backgroundColor: '#000' },
  videoTitle: { color: C.text, fontSize: 17, fontWeight: '700', marginBottom: 4 },
  dim: { color: C.dim, fontSize: 13 },
  section: { color: C.text, fontWeight: '700', fontSize: 14, marginTop: 16, marginBottom: 10 },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginBottom: 14 },
  chip: { borderWidth: 1, borderColor: C.line, borderRadius: 10, paddingVertical: 8, paddingHorizontal: 12 },
  chipActive: { borderColor: C.accent, backgroundColor: '#FF3D5726' },
  chipText: { color: C.dim, fontWeight: '600' },
  chipSize: { color: C.dim, fontSize: 11, marginTop: 2 },
  gridHead: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 },
  grid: { flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginBottom: 4 },
  tile: { width: '31.8%', aspectRatio: 1, borderRadius: 10, overflow: 'hidden', borderWidth: 2, borderColor: 'transparent', opacity: 0.45 },
  tileOn: { borderColor: C.accent, opacity: 1 },
  tileImg: { width: '100%', height: '100%', backgroundColor: '#000' },
  tileBadge: { position: 'absolute', left: 6, bottom: 5, color: '#fff', fontSize: 11, fontWeight: '700', backgroundColor: '#000A', paddingHorizontal: 5, borderRadius: 4, overflow: 'hidden' },
  check: { position: 'absolute', top: 6, right: 6, width: 22, height: 22, borderRadius: 11, borderWidth: 2, borderColor: '#fff', backgroundColor: '#0006', alignItems: 'center', justifyContent: 'center' },
  checkOn: { backgroundColor: C.accent, borderColor: C.accent },
  bar: { height: 8, backgroundColor: C.line, borderRadius: 4, overflow: 'hidden' },
  barFill: { height: 8, backgroundColor: C.accent },
  doneBox: { backgroundColor: '#2FD08A1A', borderRadius: 10, padding: 12, marginBottom: 12 },
  historyRow: { paddingVertical: 10, borderBottomWidth: 1, borderBottomColor: C.line },
  historyTitle: { color: C.text, fontSize: 14, marginBottom: 2 },
  footer: { color: C.dim, fontSize: 11, textAlign: 'center', marginTop: 30 },
  modalWrap: { flex: 1, backgroundColor: '#000A', justifyContent: 'flex-end' },
  modal: { backgroundColor: C.bg, borderTopLeftRadius: 20, borderTopRightRadius: 20, padding: 20, paddingBottom: 36 },
  label: { color: C.text, fontWeight: '600', marginTop: 12, marginBottom: 6 },
});
