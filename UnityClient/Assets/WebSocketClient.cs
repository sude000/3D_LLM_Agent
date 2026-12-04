using System;
using System.Collections;
using System.Collections.Generic;
using System.Text;
using System.Threading.Tasks;
using UnityEngine;
using NativeWebSocket;

// ------------------------------------------------------------------
// JSON veri sýnýflarý (Unity JsonUtility ile uyumlu)
// ------------------------------------------------------------------
[Serializable]
public class SingleCommand
{
    public string action;
    public string target;
    public float[] pos;
}

[Serializable]
public class MultiCommandData
{
    public string type;
    public List<SingleCommand> actions = new List<SingleCommand>();
}

[Serializable]
public class ObjectState
{
    public string name;
    public string color;
    public string kind;
    public bool movable;
    public float[] position;
    public float[] bounds_center;
    public float[] size;
}

[Serializable]
public class SceneStateData
{
    public string type = "scene_state";
    public List<ObjectState> objects = new List<ObjectState>();
}

/// <summary>Python'a gönderilen eylem sonucu geri bildirimi.</summary>
[Serializable]
public class ActionResultData
{
    public string type = "action_result";
    public bool ok = true;
    public int executed;
    public int total;
    public string message = "";
}

/// <summary>
/// Python ajaný ile WebSocket üzerinden haberleþir:
///   - Baðlanýnca ve her eylem paketinden sonra sahne durumunu (scene_state) gönderir.
///   - Gelen eylem paketlerini (move) sýrayla, yumuþak hareketle uygular.
///   - Her paketten sonra eylem sonucunu (action_result) bildirir.
/// </summary>
public class WebSocketClient : MonoBehaviour
{
    [Header("Baðlantý")]
    public string serverUrl = "ws://localhost:8080";
    [Min(0.5f)] public float reconnectDelaySeconds = 3f;

    [Header("Etkileþimli Nesneler Listesi")]
    public List<GameObject> interactiveObjects = new List<GameObject>();

    [Header("Hareket Animasyonu")]
    [Tooltip("Kapalýysa nesneler anýnda ýþýnlanýr.")]
    public bool smoothMovement = true;
    [Min(0.1f)] public float moveSpeed = 8f;            // birim / saniye
    [Min(0.05f)] public float minStepDuration = 0.15f;  // sn
    [Min(0.1f)] public float maxStepDuration = 1.2f;    // sn
    [Min(0f)] public float pauseBetweenSteps = 0.05f;   // sn

    private WebSocket websocket;
    private bool isQuitting;
    private bool sendStateRequested;
    private bool isExecuting;

    private readonly Queue<string> incoming = new Queue<string>();
    private readonly object queueLock = new object();
    private readonly Dictionary<string, GameObject> lookup = new Dictionary<string, GameObject>();

    private bool IsOpen => websocket != null && websocket.State == WebSocketState.Open;

    // ------------------------------------------------------------------
    // YAÞAM DÖNGÜSÜ
    // ------------------------------------------------------------------
    private void Start()
    {
        BuildLookup();
        _ = ConnectLoop();
    }

    private void Update()
    {
#if !UNITY_WEBGL || UNITY_EDITOR
        websocket?.DispatchMessageQueue();
#endif
        // Að thread'inden gelen istekler Unity API'sine yalnýzca ana thread'de dokunur
        if (sendStateRequested && IsOpen)
        {
            sendStateRequested = false;
            _ = SendSceneStateAsync();
        }

        if (!isExecuting)
        {
            string next = null;
            lock (queueLock)
            {
                if (incoming.Count > 0) next = incoming.Dequeue();
            }
            if (next != null) StartCoroutine(ExecuteMessage(next));
        }
    }

    private void OnDestroy() => Shutdown();
    private void OnApplicationQuit() => Shutdown();

    private void Shutdown()
    {
        isQuitting = true;
        if (websocket != null && websocket.State == WebSocketState.Open)
        {
            _ = websocket.Close();
        }
    }

    private void BuildLookup()
    {
        lookup.Clear();
        foreach (GameObject go in interactiveObjects)
        {
            if (go == null) continue;
            string key = go.name.ToLowerInvariant();
            if (lookup.ContainsKey(key))
            {
                Debug.LogWarning($"[Unity] Ayný isimde birden fazla nesne var: '{go.name}'. Nesne adlarý benzersiz olmalý.");
                continue;
            }
            lookup[key] = go;
        }
    }

    // ------------------------------------------------------------------
    // BAÐLANTI (tek döngü: kopunca bekle, yeniden baðlan)
    // ------------------------------------------------------------------
    private async Task ConnectLoop()
    {
        while (!isQuitting)
        {
            websocket = new WebSocket(serverUrl);

            websocket.OnOpen += () =>
            {
                Debug.Log("[Unity] WebSocket baðlantýsý baþarýlý.");
                sendStateRequested = true;
            };
            websocket.OnError += (e) => Debug.LogWarning("[Unity] WebSocket hatasý: " + e);
            websocket.OnClose += (code) => Debug.LogWarning("[Unity] WebSocket kapandý: " + code);
            websocket.OnMessage += (bytes) =>
            {
                string message = Encoding.UTF8.GetString(bytes);
                Debug.Log("[Unity] Gelen mesaj: " + message);
                lock (queueLock) { incoming.Enqueue(message); }
            };

            try
            {
                // NativeWebSocket: baðlantý kapanana kadar bu çaðrý geri dönmez
                await websocket.Connect();
            }
            catch (Exception ex)
            {
                Debug.LogWarning("[Unity] Baðlanýlamadý: " + ex.Message);
            }

            if (isQuitting) break;
            Debug.Log($"[Unity] {reconnectDelaySeconds:0.#} sn sonra yeniden baðlanýlacak...");
            await Task.Delay(TimeSpan.FromSeconds(reconnectDelaySeconds));
        }
    }

    private async Task SendTextSafe(string message)
    {
        try
        {
            if (IsOpen) await websocket.SendText(message);
        }
        catch (Exception ex)
        {
            Debug.LogWarning("[Unity] Mesaj gönderilemedi: " + ex.Message);
        }
    }

    private async Task SendSceneStateAsync()
    {
        string json = GetSceneStateJson();   // Unity API: ana thread'de üretilir
        await SendTextSafe(json);
        Debug.Log("[Unity] Sahne durumu Python'a gönderildi: " + json);
    }

    [ContextMenu("Sahne durumunu þimdi gönder")]
    public void SendSceneStateToPython() => _ = SendSceneStateAsync();

    // ------------------------------------------------------------------
    // EYLEM ÝÞLEME (sýralý, tek seferde bir paket)
    // ------------------------------------------------------------------
    private IEnumerator ExecuteMessage(string json)
    {
        isExecuting = true;

        MultiCommandData data = null;
        var result = new ActionResultData();
        try
        {
            data = JsonUtility.FromJson<MultiCommandData>(json);
        }
        catch (Exception ex)
        {
            result.ok = false;
            result.message = "JSON ayrýþtýrýlamadý: " + ex.Message;
        }

        if (data != null && data.actions != null && data.actions.Count > 0)
        {
            result.total = data.actions.Count;
            var errors = new List<string>();

            for (int i = 0; i < data.actions.Count; i++)
            {
                SingleCommand cmd = data.actions[i];

                if (cmd == null || cmd.action != "move")
                {
                    errors.Add($"adým {i + 1}: desteklenmeyen eylem");
                    continue;
                }
                GameObject obj = null;
                if (string.IsNullOrEmpty(cmd.target) ||
                    !lookup.TryGetValue(cmd.target.ToLowerInvariant(), out obj) || obj == null)
                {
                    errors.Add($"adým {i + 1}: '{cmd.target}' nesnesi bulunamadý");
                    continue;
                }
                if (cmd.pos == null || cmd.pos.Length != 3 ||
                    float.IsNaN(cmd.pos[0]) || float.IsNaN(cmd.pos[1]) || float.IsNaN(cmd.pos[2]) ||
                    float.IsInfinity(cmd.pos[0]) || float.IsInfinity(cmd.pos[1]) || float.IsInfinity(cmd.pos[2]))
                {
                    errors.Add($"adým {i + 1}: pos geçersiz");
                    continue;
                }

                Vector3 offset = new Vector3(cmd.pos[0], cmd.pos[1], cmd.pos[2]);
                yield return MoveRoutine(obj, offset);
                result.executed++;
                Debug.Log($"[Unity] Adým {i + 1}/{data.actions.Count}: {obj.name} {offset} kaydýrýldý. Yeni konum: {obj.transform.position}");

                if (i < data.actions.Count - 1 && pauseBetweenSteps > 0f)
                    yield return new WaitForSeconds(pauseBetweenSteps);
            }

            result.ok = errors.Count == 0;
            if (!result.ok) result.message = string.Join("; ", errors);
        }
        else if (result.ok)
        {
            // Eylem içermeyen mesaj (ör. baþka tür paket): yok say
            isExecuting = false;
            yield break;
        }

        // Dönüþümlerin/Bounds'un güncellenmesi için bir kare bekle, sonra sonucu ve güncel sahneyi bildir
        yield return null;
        _ = SendTextSafe(JsonUtility.ToJson(result));
        _ = SendSceneStateAsync();

        isExecuting = false;
    }

    private IEnumerator MoveRoutine(GameObject obj, Vector3 offset)
    {
        // Fizik motoru animasyonla çakýþmasýn: hareket süresince kinematik yap
        Rigidbody rb = obj.GetComponent<Rigidbody>();
        bool wasKinematic = false;
        if (rb != null)
        {
            wasKinematic = rb.isKinematic;
            rb.isKinematic = true;
        }

        Vector3 start = obj.transform.position;
        Vector3 end = start + offset;

        if (!smoothMovement || offset.magnitude < 1e-4f)
        {
            obj.transform.position = end;
        }
        else
        {
            float duration = Mathf.Clamp(offset.magnitude / moveSpeed, minStepDuration, maxStepDuration);
            float t = 0f;
            while (t < 1f)
            {
                if (obj == null) yield break;
                t += Time.deltaTime / duration;
                obj.transform.position = Vector3.Lerp(start, end, Mathf.SmoothStep(0f, 1f, Mathf.Clamp01(t)));
                yield return null;
            }
            if (obj != null) obj.transform.position = end;
        }

        if (obj != null && rb != null) rb.isKinematic = wasKinematic;
    }

    // ------------------------------------------------------------------
    // SAHNE DURUMU
    // ------------------------------------------------------------------
    public string GetSceneStateJson()
    {
        var stateData = new SceneStateData();

        foreach (GameObject obj in interactiveObjects)
        {
            if (obj == null) continue;

            string lowerName = obj.name.ToLowerInvariant();
            var state = new ObjectState
            {
                name = lowerName,
                color = DetectObjectColor(obj),
                kind = InferObjectKind(lowerName),
            };
            state.movable = InferMovable(state.kind);

            Vector3 pos = obj.transform.position;
            state.position = new[] { R(pos.x), R(pos.y), R(pos.z) };

            Bounds b = GetCombinedBounds(obj);
            state.bounds_center = new[] { R(b.center.x), R(b.center.y), R(b.center.z) };
            state.size = new[]
            {
                R(Mathf.Max(b.size.x, 0.05f)),
                R(Mathf.Max(b.size.y, 0.05f)),
                R(Mathf.Max(b.size.z, 0.05f))
            };

            stateData.objects.Add(state);
        }

        return JsonUtility.ToJson(stateData);
    }

    private static float R(float v) => (float)Math.Round(v, 3);

    /// <summary>Tek veya çok parçalý (prefab) nesnenin dünya koordinatýndaki birleþik sýnýrlarý.</summary>
    private Bounds GetCombinedBounds(GameObject obj)
    {
        Renderer[] renderers = obj.GetComponentsInChildren<Renderer>();
        if (renderers.Length > 0)
        {
            Bounds combined = renderers[0].bounds;
            for (int i = 1; i < renderers.Length; i++) combined.Encapsulate(renderers[i].bounds);
            return combined;
        }

        Collider[] colliders = obj.GetComponentsInChildren<Collider>();
        if (colliders.Length > 0)
        {
            Bounds combined = colliders[0].bounds;
            for (int i = 1; i < colliders.Length; i++) combined.Encapsulate(colliders[i].bounds);
            return combined;
        }

        return new Bounds(obj.transform.position, Vector3.one);
    }

    private string InferObjectKind(string n)
    {
        if (n.Contains("truck") || n.Contains("car") || n.Contains("vehicle") || n.Contains("araba") || n.Contains("kamyon")) return "vehicle";
        if (n.Contains("table") || n.Contains("masa")) return "table";
        if (n.Contains("door") || n.Contains("kapý") || n.Contains("kapi")) return "door";
        if (n.Contains("chair") || n.Contains("sandalye")) return "chair";
        return "object";
    }

    // Sabit mobilya ve yapý elemanlarý (masa, kapý) hareket ettirilemez
    private bool InferMovable(string kind) => !(kind == "table" || kind == "door");

    // ------------------------------------------------------------------
    // RENK TESPÝTÝ
    // Öncelik: nesne adýndaki renk kelimesi -> malzeme rengi (HSV) -> malzeme adýndaki renk kelimesi
    // (Alt dize yerine kelime eþleþmesi: "colored" içindeki "red" yanlýþ eþleþmesi önlenir.)
    // ------------------------------------------------------------------
    private static readonly string[][] ColorWords =
    {
        new[] { "yellow", "sarý" }, new[] { "sari", "sarý" }, new[] { "brown", "kahverengi" }, new[] { "kahverengi", "kahverengi" },
        new[] { "white", "beyaz" }, new[] { "beyaz", "beyaz" }, new[] { "red", "kýrmýzý" }, new[] { "kirmizi", "kýrmýzý" },
        new[] { "blue", "mavi" }, new[] { "mavi", "mavi" }, new[] { "green", "yeþil" }, new[] { "yesil", "yeþil" },
        new[] { "black", "siyah" }, new[] { "siyah", "siyah" }, new[] { "gray", "gri" }, new[] { "grey", "gri" }, new[] { "gri", "gri" },
        new[] { "orange", "turuncu" }, new[] { "turuncu", "turuncu" }, new[] { "purple", "mor" }, new[] { "mor", "mor" },
    };
    private static readonly char[] Separators = { '_', ' ', '-', '.', '(', ')', '/' };

    private static string ColorFromWords(string text)
    {
        foreach (string token in text.ToLowerInvariant().Split(Separators, StringSplitOptions.RemoveEmptyEntries))
            foreach (string[] pair in ColorWords)
                if (token == pair[0]) return pair[1];
        return null;
    }

    private string DetectObjectColor(GameObject obj)
    {
        string byName = ColorFromWords(obj.name);
        if (byName != null) return byName;

        // Nesnenin en büyük (gövde) renderer'ý: kamyonda tekerlek yerine kasa okunur
        Renderer main = null;
        float bestVolume = -1f;
        foreach (Renderer r in obj.GetComponentsInChildren<Renderer>())
        {
            Vector3 s = r.bounds.size;
            float volume = s.x * s.y * s.z;
            if (volume > bestVolume) { bestVolume = volume; main = r; }
        }
        if (main == null) return "bilinmiyor";

        // sharedMaterial: .material her çaðrýda malzeme kopyasý üretir (bellek sýzýntýsý)
        Material mat = main.sharedMaterial;
        if (mat == null) return "bilinmiyor";

        if (mat.HasProperty("_BaseColor")) return ClassifyColor(mat.GetColor("_BaseColor"));
        if (mat.HasProperty("_Color")) return ClassifyColor(mat.GetColor("_Color"));

        string byMat = ColorFromWords(mat.name);
        return byMat ?? "renkli";
    }

    private string ClassifyColor(Color c)
    {
        Color.RGBToHSV(c, out float h, out float s, out float v);
        if (v < 0.2f) return "siyah";
        if (s < 0.15f) return v > 0.8f ? "beyaz" : "gri";

        float deg = h * 360f;
        if (deg < 15f || deg >= 345f) return v < 0.45f ? "kahverengi" : "kýrmýzý";
        if (deg < 40f) return v < 0.6f ? "kahverengi" : "turuncu";
        if (deg < 70f) return "sarý";
        if (deg < 170f) return "yeþil";
        if (deg < 260f) return "mavi";
        return "mor";
    }
}