/*
# Creator - Michael McCLure
# Maintainer - 0hex01
# Email - inbox@primarymail.org
*/

package com.hex01.remoteradio

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.content.res.ColorStateList
import android.graphics.Color
import android.view.Gravity
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.webkit.HttpAuthHandler
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.RecyclerView
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class MainActivity : AppCompatActivity() {

    companion object {
        @Volatile private var connected = false
        private var statusJob: Job? = null
    }

    private lateinit var serverIp: EditText
    private lateinit var authToken: EditText
    private lateinit var statusText: TextView
    private lateinit var listenersText: TextView
    private lateinit var playlistCount: TextView
    private lateinit var selectedCount: TextView
    private lateinit var playbackState: TextView
    private lateinit var playSelected: Button
    private lateinit var orderButton: Button
    private lateinit var randomButton: Button
    private lateinit var musicList: RecyclerView
    private lateinit var webRemote: WebView

    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(10, TimeUnit.SECONDS)
        .writeTimeout(10, TimeUnit.SECONDS)
        .build()
    private val playlistClient = client.newBuilder()
        .readTimeout(150, TimeUnit.SECONDS)
        .build()
    private var currentPath = ""
    private var musicFiles = mutableListOf<MusicFile>()
    private var directories = mutableListOf<MusicDirectory>()
    private val selectedMusic = linkedMapOf<String, PlaylistSelection>()
    private lateinit var musicAdapter: MusicAdapter

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        serverIp = findViewById(R.id.serverIp)
        authToken = findViewById(R.id.authToken)
        statusText = findViewById(R.id.statusText)
        listenersText = findViewById(R.id.listenersText)
        playlistCount = findViewById(R.id.playlistCount)
        selectedCount = findViewById(R.id.selectedCount)
        playbackState = findViewById(R.id.playbackState)
        playSelected = findViewById(R.id.playSelectedBtn)
        orderButton = findViewById(R.id.orderBtn)
        randomButton = findViewById(R.id.randomBtn)
        musicList = findViewById(R.id.musicList)
        webRemote = findViewById(R.id.webRemote)
        webRemote.settings.javaScriptEnabled = true
        webRemote.settings.cacheMode = android.webkit.WebSettings.LOAD_NO_CACHE
        webRemote.webViewClient = object : WebViewClient() {
            override fun onReceivedHttpAuthRequest(
                view: WebView, handler: HttpAuthHandler, host: String, realm: String
            ) {
                handler.proceed("", authToken.text.toString().trim())
            }
        }
        findViewById<Button>(R.id.webRemoteBtn).setOnClickListener { toggleWebRemote() }
        findViewById<Button>(R.id.trixieTokenBtn).setOnClickListener {
            authToken.setText(BuildConfig.TRIXIE_TOKEN)
            if (BuildConfig.TRIXIE_SERVER.isNotBlank()) serverIp.setText(BuildConfig.TRIXIE_SERVER)
        }
        findViewById<Button>(R.id.kodachiTokenBtn).setOnClickListener {
            authToken.setText(BuildConfig.KODACHI_TOKEN)
            if (BuildConfig.KODACHI_SERVER.isNotBlank()) serverIp.setText(BuildConfig.KODACHI_SERVER)
        }

        musicAdapter = createMusicAdapter(emptyList())
        musicList.layoutManager = LinearLayoutManager(this)
        musicList.adapter = musicAdapter

        // Load saved settings
        val prefs = getSharedPreferences("RemoteRadio", MODE_PRIVATE)
        serverIp.setText(prefs.getString("serverIp", ""))
        authToken.setText(prefs.getString("authToken", ""))

        findViewById<Button>(R.id.connectBtn).setOnClickListener { connect() }
        findViewById<Button>(R.id.disconnectBtn).setOnClickListener { disconnect() }

        // Command buttons
        // toggle buttons mirror the desktop GUI - label shows current state
        setupToggle(R.id.streamBtn, "Start stream", "Stop stream", "stream", "stream-off")
        setupToggle(R.id.micBtn, "Mic", "Mic", "stream-micon", "stream-micoff")
        setupToggle(R.id.spkBtn, "Speakers", "Speakers", "stream-spk", "stream-nospk")
        setupToggle(R.id.headsetBtn, "Headset", "Headset", "stream-headset", "stream-headset", true)
        setupToggle(R.id.firefoxBtn, "Firefox", "Firefox", "stream-firefox", "stream-firefox", true)
        findViewById<Button>(R.id.michpBtn).setOnClickListener { sendCommand("stream-michp") }
        findViewById<Button>(R.id.allBtn).setOnClickListener { sendCommand("stream-all") }
        findViewById<Button>(R.id.phoneBtn).setOnClickListener { sendCommand("stream-phone") }
        findViewById<Button>(R.id.micbtBtn).setOnClickListener { sendCommand("stream-micbt") }
        findViewById<Button>(R.id.meetMuteBtn).setOnClickListener { sendCommand("meet-mute") }

        // Playlist buttons
        findViewById<Button>(R.id.addSongBtn).setOnClickListener { pickSong() }
        playSelected.setOnClickListener { submitSelection() }
        findViewById<Button>(R.id.playBtn).setOnClickListener { playlistAction("play") }
        findViewById<Button>(R.id.pauseBtn).setOnClickListener { playlistAction("pause") }
        findViewById<Button>(R.id.stopBtn).setOnClickListener { playlistAction("stop") }
        orderButton.setOnClickListener { playlistAction("order") }
        randomButton.setOnClickListener { playlistAction("random") }
        findViewById<Button>(R.id.clearPlaylistBtn).setOnClickListener {
            playlistAction("clear") { selectedMusic.clear(); updateSelectionCount() }
        }
        findViewById<Button>(R.id.backBtn).setOnClickListener { goBack() }
        onBackPressedDispatcher.addCallback(this, object : androidx.activity.OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (currentPath.isNotEmpty()) goBack() else finish()
            }
        })
        updateSelectionCount()
        if (serverIp.text.isNotBlank() && authToken.text.isNotBlank()) {
            if (connected) {
                statusText.text = "Connected"
                statusText.setBackgroundColor(0xFF4CAF27.toInt())
                updateSelectionCount()
                startStatusPoll()
            } else {
                connect()
            }
        }
    }

    private fun apiBase(): String {
        var ip = serverIp.text.toString().trim()
        if (ip.isEmpty()) return ""
        if (ip.startsWith("http://") || ip.startsWith("https://")) return ip.removeSuffix("/")
        if (ip.any { it.isLetter() }) return "https://$ip"
        if (ip.contains(':')) return "http://$ip"
        return "http://$ip:8082"
    }

    private fun requestBatteryExemption() {
        val pm = getSystemService(PowerManager::class.java)
        if (pm.isIgnoringBatteryOptimizations(packageName)) return
        try {
            startActivity(Intent(
                Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                Uri.parse("package:$packageName")))
        } catch (e: Exception) {
            try {
                startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
            } catch (_: Exception) {}
        }
    }

    private fun toggleWebRemote() {
        if (!connected) {
            Toast.makeText(this, "Connect to the server first", Toast.LENGTH_SHORT).show()
            return
        }
        if (webRemote.visibility == View.VISIBLE) {
            webRemote.visibility = View.GONE
            return
        }
        val base = apiBase()
        if (Uri.parse(base).host.isNullOrEmpty()) {
            Toast.makeText(this, "Enter the server address first", Toast.LENGTH_SHORT).show()
            return
        }
        webRemote.loadUrl("$base/api/web", mapOf(
            "Authorization" to "Bearer ${authToken.text.toString().trim()}"))
        webRemote.visibility = View.VISIBLE
    }

    private fun connect() {
        val ip = serverIp.text.toString().trim()
        val token = authToken.text.toString().trim()
        if (ip.isEmpty() || token.isEmpty()) {
            Toast.makeText(this, "Enter the server address and its auth token", Toast.LENGTH_SHORT).show()
            return
        }

        statusText.text = "Connecting..."
        CoroutineScope(Dispatchers.IO).launch {
            try {
                val url = "${apiBase()}/api/status"
                val request = Request.Builder().url(url)
                    .header("Authorization", "Bearer $token").build()
                val code = client.newCall(request).execute().use { it.code }
                runOnUiThread {
                    if (code in 200..299) {
                        connected = true
                        getSharedPreferences("RemoteRadio", MODE_PRIVATE).edit()
                            .putString("serverIp", ip).putString("authToken", token).apply()
                        statusText.text = "Connected"
                        statusText.setBackgroundColor(0xFF4CAF27.toInt())
                        startService(Intent(this@MainActivity, RemoteService::class.java))
                        requestBatteryExemption()
                        startStatusPoll()
                        updateSelectionCount()
                        playlistAction("play")
                    } else {
                        connected = false
                        statusText.text = "Connection failed ($code)"
                        statusText.setBackgroundColor(0xFFF44336.toInt())
                        playbackState.text = if (code == 401) "Auth failed — check the server token" else "Server request failed ($code)"
                        updateSelectionCount()
                    }
                }
            } catch (error: Exception) {
                android.util.Log.e("RemoteRadio", "Connection request failed: ${error.javaClass.simpleName}")
                runOnUiThread {
                    connected = false
                    statusText.text = "Error: ${error.javaClass.simpleName}"
                    statusText.setBackgroundColor(0xFFF44336.toInt())
                    playbackState.text = "Unable to reach server"
                    updateSelectionCount()
                }
            }
        }
    }

    private fun disconnect() {
        android.util.Log.w("RemoteRadio", "disconnect() called")
        connected = false
        statusJob?.cancel()
        stopService(Intent(this, RemoteService::class.java))
        currentPath = ""
        runOnUiThread {
            statusText.text = "Disconnected"
            statusText.setBackgroundColor(0xFFF44336.toInt())
            listenersText.text = "Listeners: --"
            musicList.visibility = View.GONE
            findViewById<Button>(R.id.backBtn).isEnabled = false
            updateSelectionCount()
        }
    }

    private fun startStatusPoll() {
        statusJob?.cancel()
        statusJob = CoroutineScope(Dispatchers.IO).launch {
            var failures = 0
            while (connected) {
                try {
                    val token = authToken.text.toString().trim()
                    val url = "${apiBase()}/api/status"
                    val request = Request.Builder()
                        .url(url)
                        .header("Authorization", "Bearer $token")
                        .build()
                    client.newCall(request).execute().use { response ->
                        if (response.isSuccessful) {
                            failures = 0
                            val json = JSONObject(response.body?.string() ?: "{}")
                            val listeners = json.optInt("listeners", 0)
                            val active = json.optBoolean("active", false)
                            runOnUiThread {
                                statusText.text = "Connected"
                                statusText.setBackgroundColor(0xFF4CAF27.toInt())
                                listenersText.text = "Listeners: $listeners (${if (active) "LIVE" else "OFFLINE"})"
                            }
                        }
                    }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    android.util.Log.e("RemoteRadio", "status poll failed: ${e.javaClass.simpleName}: ${e.message}")
                    if (++failures >= 20) {
                        android.util.Log.w("RemoteRadio", "20 consecutive poll failures - disconnecting")
                        connected = false
                        runOnUiThread {
                            statusText.text = "Disconnected"
                            statusText.setBackgroundColor(0xFFF44336.toInt())
                        }
                        break
                    }
                    runOnUiThread {
                        statusText.text = "Reconnecting… ($failures)"
                        statusText.setBackgroundColor(0xFFFFA726.toInt())
                    }
                }
                delay(3000)
            }
        }
    }

    private fun setupToggle(id: Int, onText: String, offText: String,
                            onCmd: String, offCmd: String, offArg: Boolean = false) {
        val b = findViewById<Button>(id)
        var on = false
        fun paint() { b.text = "${if (on) offText else onText}\n(${if (on) "on" else "off"})" }
        paint()
        b.setOnClickListener {
            on = !on
            paint()
            sendCommand(if (on) offCmd else onCmd, if (!on && offArg) "off" else null)
        }
    }

    private fun sendCommand(cmd: String) { sendCommand(cmd, null) }

    private fun sendCommand(cmd: String, arg: String?) {
        if (!connected) {
            Toast.makeText(this, "Not connected", Toast.LENGTH_SHORT).show()
            return
        }

        CoroutineScope(Dispatchers.IO).launch {
            try {
                val token = authToken.text.toString().trim()
                val url = "${apiBase()}/api/command"
                val json = JSONObject().put("command", cmd)
                if (arg != null) json.put("arg", arg)
                val body = json.toString().toRequestBody("application/json".toMediaType())
                val request = Request.Builder()
                    .url(url)
                    .header("Authorization", "Bearer $token")
                    .post(body)
                    .build()
                val response = client.newCall(request).execute()
                runOnUiThread {
                    if (response.isSuccessful) {
                        Toast.makeText(this@MainActivity, "Sent: $cmd", Toast.LENGTH_SHORT).show()
                    } else {
                        Toast.makeText(this@MainActivity, "Failed: $cmd", Toast.LENGTH_SHORT).show()
                    }
                }
            } catch (e: IOException) {
                runOnUiThread {
                    Toast.makeText(this@MainActivity, "Error: ${e.message}", Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    private fun pickSong() {
        android.util.Log.d("RemoteRadio", "pickSong called, connected: $connected")
        if (!connected) {
            android.util.Log.d("RemoteRadio", "Not connected, showing toast")
            Toast.makeText(this, "Not connected", Toast.LENGTH_SHORT).show()
            return
        }

        android.util.Log.d("RemoteRadio", "Loading music directory: $currentPath")
        loadMusicDirectory(currentPath)
    }

    private fun loadMusicDirectory(path: String) {
        val token = authToken.text.toString().trim()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                android.util.Log.d("RemoteRadio", "Loading music directory: $path")
                val endpoint = if (path.isEmpty()) "/api/music"
                    else "/api/music/" + path.split('/').joinToString("/") {
                        URLEncoder.encode(it, "UTF-8").replace("+", "%20")
                    }
                val url = "${apiBase()}$endpoint"
                
                android.util.Log.d("RemoteRadio", "Request URL: $url")
                
                val request = Request.Builder()
                    .url(url)
                    .header("Authorization", "Bearer $token")
                    .build()
                val response = client.newCall(request).execute()
                
                android.util.Log.d("RemoteRadio", "Response code: ${response.code}")
                android.util.Log.d("RemoteRadio", "Response message: ${response.message}")
                
                if (response.isSuccessful) {
                    val responseBody = response.body?.string()
                    android.util.Log.d("RemoteRadio", "Response body length: ${responseBody?.length}")
                    android.util.Log.d("RemoteRadio", "Response body preview: ${responseBody?.take(200)}")
                    
                    val json = JSONObject(responseBody ?: "{}")
                    val dirsArray = json.optJSONArray("directories")
                    val filesArray = json.optJSONArray("files")
                    val newPath = json.optString("current_path", "")
                    
                    android.util.Log.d("RemoteRadio", "Directories count: ${dirsArray?.length()}")
                    android.util.Log.d("RemoteRadio", "Files count: ${filesArray?.length()}")
                    android.util.Log.d("RemoteRadio", "Current path: $newPath")
                    
                    directories.clear()
                    musicFiles.clear()
                    
                    if (dirsArray != null) {
                        for (i in 0 until dirsArray.length()) {
                            val dirObj = dirsArray.getJSONObject(i)
                            directories.add(MusicDirectory(
                                dirObj.getString("name"),
                                dirObj.getString("path")
                            ))
                        }
                    }
                    
                    if (filesArray != null) {
                        for (i in 0 until filesArray.length()) {
                            val fileObj = filesArray.getJSONObject(i)
                            musicFiles.add(MusicFile(
                                fileObj.getString("name"),
                                fileObj.getString("path"),
                                fileObj.getString("relative_path")
                            ))
                        }
                    }
                    
                    currentPath = newPath
                    
                    // Combine directories and files into a single list
                    val items = mutableListOf<MusicItem>()
                    directories.forEach { items.add(MusicItem.Directory(it)) }
                    musicFiles.forEach { items.add(MusicItem.File(it)) }
                    
                    android.util.Log.d("RemoteRadio", "Total items: ${items.size}")
                    
                    runOnUiThread {
                        musicAdapter = createMusicAdapter(items)
                        musicList.adapter = musicAdapter
                        musicList.visibility = if (items.isEmpty()) View.GONE else View.VISIBLE
                        if (items.isEmpty()) {
                            Toast.makeText(this@MainActivity, "No music files in this directory", Toast.LENGTH_SHORT).show()
                        } else {
                            Toast.makeText(this@MainActivity, "Loaded ${items.size} items", Toast.LENGTH_SHORT).show()
                        }
                    }
                } else {
                    android.util.Log.e("RemoteRadio", "Failed to load music: ${response.code}")
                    runOnUiThread {
                        Toast.makeText(this@MainActivity, "Failed to load music list (${response.code})", Toast.LENGTH_SHORT).show()
                    }
                }
            } catch (e: Exception) {
                android.util.Log.e("RemoteRadio", "Error loading music directory", e)
                runOnUiThread {
                    Toast.makeText(this@MainActivity, "Error: ${e.javaClass.simpleName}: ${e.message}", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun navigateToDirectory(path: String) {
        currentPath = path
        loadMusicDirectory(path)
        findViewById<Button>(R.id.backBtn).isEnabled = path.isNotEmpty()
    }

    private fun goBack() {
        if (currentPath.isEmpty()) return
        val parentPath = currentPath.substringBeforeLast('/', missingDelimiterValue = "")
        currentPath = parentPath
        loadMusicDirectory(parentPath)
        findViewById<Button>(R.id.backBtn).isEnabled = parentPath.isNotEmpty()
    }

    private fun createMusicAdapter(items: List<MusicItem>) = MusicAdapter(
        items = items,
        isSelected = { item -> selectedMusic.containsKey(item.selectionKey()) },
        onDirectoryClick = { directory -> navigateToDirectory(directory.path) },
        onToggle = { item, checked ->
            val selection = item.toSelection()
            if (checked) selectedMusic[selection.key] = selection
            else selectedMusic.remove(selection.key)
            android.util.Log.d("RemoteRadio", "playlist selection count=${selectedMusic.size}")
            updateSelectionCount()
        }
    )

    private fun updateSelectionCount() {
        selectedCount.text = if (selectedMusic.isEmpty()) getString(R.string.selected_count_zero)
        else getString(R.string.selected_count, selectedMusic.size)
        playSelected.isEnabled = selectedMusic.isNotEmpty() && connected
        findViewById<Button>(R.id.addSongBtn).isEnabled = connected
        findViewById<Button>(R.id.backBtn).isEnabled = connected && currentPath.isNotEmpty()
        listOf(R.id.playBtn, R.id.pauseBtn, R.id.stopBtn, R.id.orderBtn, R.id.randomBtn,
            R.id.clearPlaylistBtn).forEach { findViewById<Button>(it).isEnabled = connected }
        if (!connected) playbackState.text = "Connect before using playlist controls"
        musicAdapter.notifyDataSetChanged()
    }

    private fun submitSelection() {
        if (!connected) {
            playbackState.text = "Connect before playing selected music"
            Toast.makeText(this, "Connect to the server first", Toast.LENGTH_SHORT).show()
            return
        }
        if (selectedMusic.isEmpty()) {
            playbackState.text = "Select a song or folder first"
            Toast.makeText(this, R.string.selected_count_zero, Toast.LENGTH_SHORT).show()
            return
        }
        val body = JSONObject().put("selections", JSONArray().apply {
            selectedMusic.values.forEach { item ->
                put(JSONObject().put("type", item.type).put("path", item.path))
            }
        })
        playlistAction("replace", body) { selectedMusic.clear(); updateSelectionCount() }
    }

    private fun refreshPlaylist() = playlistRequest("GET")

    private fun playlistAction(action: String, extra: JSONObject = JSONObject(), onSuccess: () -> Unit = {}) {
        playlistRequest("POST", JSONObject(extra.toString()).put("action", action), onSuccess)
    }

    private fun playlistRequest(method: String, body: JSONObject? = null, onSuccess: () -> Unit = {}) {
        if (!connected) {
            playbackState.text = "Connect before using playlist controls"
            Toast.makeText(this, "Connect to the server first", Toast.LENGTH_SHORT).show()
            return
        }
        val token = authToken.text.toString().trim()
        val url = "${apiBase()}/api/playlist"
        val request = Request.Builder().url(url).header("Authorization", "Bearer $token").apply {
            if (method == "POST") {
                post((body ?: JSONObject()).toString().toRequestBody("application/json".toMediaType()))
            }
        }.build()
        val action = body?.optString("action", "status") ?: "status"
        val selectionCount = body?.optJSONArray("selections")?.length() ?: 0
        android.util.Log.d("RemoteRadio", "playlist request method=$method action=$action selections=$selectionCount")
        CoroutineScope(Dispatchers.IO).launch {
            try {
                playlistClient.newCall(request).execute().use { response ->
                    val result = JSONObject(response.body?.string().orEmpty())
                    if (!response.isSuccessful) {
                        android.util.Log.w("RemoteRadio", "playlist request failed action=$action code=${response.code}")
                        runOnUiThread {
                            if (response.code == 401) {
                                android.util.Log.w("RemoteRadio", "401 on playlist request - marking disconnected")
                                connected = false
                                statusText.text = "Authentication failed"
                                statusText.setBackgroundColor(0xFFF44336.toInt())
                                updateSelectionCount()
                            }
                            playbackState.text = result.optString("error", "Playlist request failed (${response.code})")
                            Toast.makeText(this@MainActivity, playbackState.text, Toast.LENGTH_LONG).show()
                        }
                        return@use
                    }
                    android.util.Log.i("RemoteRadio", "playlist request succeeded action=$action count=${result.optInt("count", 0)}")
                    runOnUiThread {
                        playlistCount.text = "Playlist: ${result.optInt("count", 0)} tracks"
                        playbackState.text = "${result.optString("playback", "Stopped")} · " +
                            if (result.optBoolean("random")) getString(R.string.play_random)
                            else getString(R.string.play_order)
                        val random = result.optBoolean("random")
                        orderButton.isSelected = !random
                        randomButton.isSelected = random
                        orderButton.backgroundTintList = ColorStateList.valueOf(
                            Color.parseColor(if (random) "#CFD8DC" else "#2196F3"))
                        randomButton.backgroundTintList = ColorStateList.valueOf(
                            Color.parseColor(if (random) "#2196F3" else "#CFD8DC"))
                        onSuccess()
                    }
                }
            } catch (error: Exception) {
                android.util.Log.e("RemoteRadio", "playlist request failed action=$action error=${error.javaClass.simpleName}")
                runOnUiThread {
                    playbackState.text = "Playlist error: ${error.message ?: error.javaClass.simpleName}"
                    Toast.makeText(this@MainActivity, playbackState.text, Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        statusJob?.cancel()
    }
}

data class MusicFile(
    val name: String,
    val path: String,
    val relativePath: String
)

data class MusicDirectory(
    val name: String,
    val path: String
)

sealed class MusicItem {
    data class Directory(val dir: MusicDirectory) : MusicItem()
    data class File(val file: MusicFile) : MusicItem()
}

data class PlaylistSelection(val type: String, val path: String, val name: String) {
    val key: String get() = "$type:$path"
}

private fun MusicItem.selectionKey(): String = when (this) {
    is MusicItem.Directory -> "directory:${dir.path}"
    is MusicItem.File -> "file:${file.relativePath}"
}

private fun MusicItem.toSelection(): PlaylistSelection = when (this) {
    is MusicItem.Directory -> PlaylistSelection("directory", dir.path, dir.name)
    is MusicItem.File -> PlaylistSelection("file", file.relativePath, file.name)
}

class MusicAdapter(
    private val items: List<MusicItem>,
    private val isSelected: (MusicItem) -> Boolean,
    private val onDirectoryClick: (MusicDirectory) -> Unit,
    private val onToggle: (MusicItem, Boolean) -> Unit
) : RecyclerView.Adapter<MusicAdapter.MusicViewHolder>() {

    class MusicViewHolder(
        view: View,
        val checkbox: CheckBox,
        val nameText: TextView,
        val openButton: Button
    ) : RecyclerView.ViewHolder(view)

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): MusicViewHolder {
        val density = parent.resources.displayMetrics.density
        val row = LinearLayout(parent.context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding((8 * density).toInt(), 0, (8 * density).toInt(), 0)
        }
        val checkbox = CheckBox(parent.context)
        val label = TextView(parent.context).apply {
            textSize = 16f
            setPadding((8 * density).toInt(), (10 * density).toInt(), 0, (10 * density).toInt())
        }
        val openButton = Button(parent.context).apply {
            text = "Open"
            minWidth = (56 * density).toInt()
            setPadding((4 * density).toInt(), 0, (4 * density).toInt(), 0)
        }
        row.addView(checkbox, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT))
        row.addView(label, LinearLayout.LayoutParams(0,
            LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(openButton, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT))
        return MusicViewHolder(row, checkbox, label, openButton)
    }

    override fun onBindViewHolder(holder: MusicViewHolder, position: Int) {
        val item = items[position]
        when (item) {
            is MusicItem.Directory -> {
                holder.nameText.text = "📁 ${item.dir.name}"
                holder.checkbox.contentDescription = "Select folder and all nested songs: ${item.dir.name}"
                holder.openButton.visibility = View.VISIBLE
                holder.openButton.contentDescription = "Open folder ${item.dir.name}"
                holder.openButton.setOnClickListener { onDirectoryClick(item.dir) }
                holder.itemView.setOnClickListener { onDirectoryClick(item.dir) }
            }
            is MusicItem.File -> {
                holder.nameText.text = "🎵 ${item.file.name}"
                holder.checkbox.contentDescription = "Select song ${item.file.name}"
                holder.openButton.visibility = View.GONE
                holder.itemView.setOnClickListener {
                    holder.checkbox.isChecked = !holder.checkbox.isChecked
                }
            }
        }
        holder.checkbox.setOnCheckedChangeListener(null)
        holder.checkbox.isChecked = isSelected(item)
        holder.checkbox.setOnCheckedChangeListener { _, checked -> onToggle(item, checked) }
    }

    override fun getItemCount(): Int = items.size
}
