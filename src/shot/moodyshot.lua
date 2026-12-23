-- MoodyShot: the in-game half of tools/snap.py (hotkey: OBS HDR shot + game state).
-- It only reads. The host writes <game>\moodyshot_in.lua = return { "<id>", { "cvar", ... } }; this mod looks at the
-- file once per real second and answers a new id in kcd.log:
--   [MoodyShot] P<TAB>id<TAB>part     long answers: join the parts, then the R text
--   [MoodyShot] R<TAB>id<TAB>part     last part; the whole text is "key=value ;; key=value ;; ..."
-- The id found at load is old (asked before this start) and never answered. Script timers do not tick in the main
-- menu or while the game is paused: snap.py then falls back to what kcd.log holds.
-- Console: ms_status, ms_poll <ms> (0 = off). Log tag [MoodyShot].

MoodyShot = MoodyShot or {}
local M = MoodyShot
local IN_FILE = "moodyshot_in.lua"
local SEP = " ;; "
local CHUNK = 3000          -- a log line is cut at ~3870 characters
M.pollMs = M.pollMs or 1000
M.answered = M.answered or 0
M.ft = M.ft or {}

-- Every line also lands in the in-game console, which cuts long lines off: wrap at 80 columns (suite rule).
local CONSOLE_COLS = 80
local TAG = "[MoodyShot] "

local function emit(text)
	for raw in (tostring(text) .. "\n"):gmatch("(.-)\n") do
		local line = raw
		local indent = line:match("^ *"):sub(1, 8)
		local width = CONSOLE_COLS - #TAG
		while #line > width do
			local cut
			for i = width + 1, math.max(math.floor(width / 2), #indent + 3), -1 do
				if line:sub(i, i) == " " then cut = i; break end
			end
			cut = cut or width
			System.LogAlways(TAG .. (line:sub(1, cut):gsub(" +$", "")))
			line = indent .. "  " .. (line:sub(cut + 1):gsub("^ +", ""))
		end
		System.LogAlways(TAG .. line)
	end
end

local function log(fmt, ...)
	local ok, msg = pcall(string.format, fmt, ...)
	emit(ok and msg or tostring(fmt))
end

local function text(v)
	if type(v) == "table" then
		if v.x then return string.format("%.4f %.4f %.4f", v.x, v.y or 0, v.z or 0) end
		if type(v[1]) == "number" then return string.format("%.4f %.4f %.4f", v[1], v[2] or 0, v[3] or 0) end
		return nil
	end
	if type(v) == "number" then return string.format("%.6g", v) end
	if type(v) == "string" or type(v) == "boolean" then return (tostring(v):gsub("[\r\n\t]", " ")) end
	return nil
end

-- Scalars of a table, one level deep: new director fields show up without a change here.
local function scalars(put, prefix, t)
	for k, v in pairs(t) do
		if type(v) ~= "table" and type(v) ~= "function" then put(prefix .. tostring(k), v) end
	end
end

local function nearest(put, pos)
	local best = {}
	for _, l in ipairs(RPG.GetLocations()) do
		local ok, p = pcall(function() return l:GetPosition() end)
		if ok and p and math.abs(p.x) + math.abs(p.y) > 1 then
			local d = math.sqrt((p.x - pos.x) ^ 2 + (p.y - pos.y) ^ 2)
			best[#best + 1] = { d, tostring(l:GetName()) }
		end
	end
	table.sort(best, function(a, b) return a[1] < b[1] end)
	for i = 1, math.min(3, #best) do
		put("place.near" .. i, string.format("%s (%.0f m)", (best[i][2]:gsub("^location_", "")), best[i][1]))
	end
end

function M.State(cvars)
	local out = {}
	local function put(key, v)
		local s = text(v)
		if s then out[#out + 1] = key .. "=" .. s end
	end
	-- every value on its own: one missing function must not cost the rest
	local function get(key, fn) local ok, v = pcall(fn); if ok then put(key, v) end end
	local function block(fn) pcall(fn) end

	get("time.day", function() return Calendar.GetWorldDay() end)
	get("time.hour", function() return Calendar.GetWorldHourOfDay() end)
	get("time.weekday", function() return Calendar.GetWorldDayOfWeek() end)
	get("time.ratio", function() return Calendar.GetWorldTimeRatio() end)
	get("time.paused", function() return Calendar.IsWorldTimePaused() end)
	get("time.faked", function() return Calendar.IsFakedTimeOfDay() end)
	get("time.night", function() return Calendar.IsNightTimeOfDay() end)

	get("camera.pos", function() return System.GetViewCameraPos() end)
	get("camera.dir", function() return System.GetViewCameraDir() end)
	get("camera.angles", function() return System.GetViewCameraAngles() end)
	get("camera.fov", function() return System.GetViewCameraFov() end)
	get("camera.pitch_deg", function()
		return math.deg(math.asin(math.max(-1, math.min(1, System.GetViewCameraDir().z))))
	end)

	block(function()
		local pos = player:GetWorldPos()
		put("player.pos", pos)
		get("player.yaw_deg", function() return math.deg(player:GetWorldAngles().z) end)
		get("player.indoors", function() return System.IsPointIndoors(pos) and true or false end)
		get("player.above_ground", function() return pos.z - System.GetTerrainElevation(pos) end)
		get("player.mounted", function()
			local w = player.player:GetPlayerHorse()   -- a WUID (or __null), the entity comes from XGenAIModule
			local h = w and w ~= __null and XGenAIModule.GetEntityByWUID(w) or nil
			return h ~= nil and h.horse ~= nil and h.horse:HasRider() and true or false
		end)
		for _, n in ipairs({ "health", "stamina", "hunger", "exhaust", "alcoholism" }) do
			get("player." .. n, function() return player.soul:GetState(n) end)
		end
		block(function() nearest(put, pos) end)
	end)

	get("weather.rain", function() return EnvironmentModule.GetRainIntensity() end)
	get("weather.wind", function() return System.GetWind() end)
	get("light.sun_color", function() return System.GetSunColor() end)
	get("light.sky_color", function() return System.GetSkyColor() end)
	get("light.ambient", function() return System.GetOutdoorAmbientColor() end)

	block(function()
		local s = MoodyWeather.s
		scalars(put, "director.", s)
		if type(s.dz) == "table" then scalars(put, "director.drizzle.", s.dz) end
	end)

	get("frame.fps", function()
		local sum = 0
		for _, v in ipairs(M.ft) do sum = sum + v end
		return #M.ft / sum
	end)
	get("frame.hdr_supported", function() return System.IsHDRSupported() end)

	for _, n in ipairs(cvars or {}) do
		get("cvar." .. tostring(n), function() return System.GetCVar(n) end)
	end
	return table.concat(out, SEP)
end

local function send(id, s)
	while #s > CHUNK do
		System.LogAlways(TAG .. "P\t" .. id .. "\t" .. s:sub(1, CHUNK))
		s = s:sub(CHUNK + 1)
	end
	System.LogAlways(TAG .. "R\t" .. id .. "\t" .. s)
end

-- the request or nil; a missing or half-written file is simply no request
local function inbox()
	local ok, t = pcall(dofile, IN_FILE)
	if ok and type(t) == "table" and t[1] then return tostring(t[1]), t[2] end
end

function M.Poll()
	M.timer = nil
	local okT, dt = pcall(System.GetFrameTime)
	if okT and type(dt) == "number" and dt > 0 then
		M.ft[#M.ft + 1] = dt
		if #M.ft > 5 then table.remove(M.ft, 1) end
	end
	local id, cvars = inbox()
	if id and id ~= M.lastId then   -- ids stay strings: game Lua numbers are single-precision floats
		M.lastId = id
		M.answered = M.answered + 1
		local ok, s = pcall(M.State, type(cvars) == "table" and cvars or nil)
		send(id, ok and s or ("error=" .. tostring(s):gsub("[\r\n\t]", " ")))
	end
	M.Arm()
end

function M.Arm()
	if M.timer then pcall(Script.KillTimer, M.timer); M.timer = nil end
	if M.pollMs > 0 then M.timer = Script.SetTimer(M.pollMs, M.Poll) end
end

function M.PollLine(line)
	local v = tonumber((tostring(line or ""):gsub('"', "")))
	if v then M.pollMs = v > 0 and math.max(250, v) or 0 end
	M.Arm()
	log("poll every %d ms (%s)", M.pollMs, M.timer and "armed" or "off")
end

function M.Status()
	log("status: poll %d ms, %s", M.pollMs, M.timer and "armed" or "off")
	log("  answered %d, last id %s", M.answered, tostring(M.lastId))
end

-- timers die when a save is loaded: re-arm on every gameplay start
-- (the old id is only forgotten, never killed: ids start again at 1, it would hit another mod's new timer)
function M:OnGameplayStarted() M.timer = nil; M.Arm() end

M.lastId = inbox()
pcall(UIAction.RegisterEventSystemListener, M, "System", "OnGameplayStarted", "OnGameplayStarted")
System.AddCCommand("ms_status", "MoodyShot.Status()", "MoodyShot: state")
System.AddCCommand("ms_poll", "MoodyShot.PollLine('%line')", "MoodyShot: <ms> request poll interval, 0 = off")
M.Arm()
log("loaded: ms_status, ms_poll")
