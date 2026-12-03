-- MoodyProbe (MoodyWeatherProbe until 2026-12-03): Phase-0 test tool for MoodyWeather (local dev tool).
-- Questions it answers:
--   1. Can mod Lua call EnvironmentModule.BlendTimeOfDay directly (no "#", no -devmode)?
--   2. What does the EnvironmentModule Lua table expose (is there a getter for the active profile)?
--   3. How does vanilla weather behave over time (rain intensity log)?
-- Commands (console):
--   mp_dump                          list EnvironmentModule/Calendar functions + weather cvars
--   mp_set <profile> [blend] [force] [rebuild]
--                                     call EnvironmentModule.BlendTimeOfDay directly
--                                     defaults: blend 0, force 1, rebuild 1
--   mp_cvar <name> [value]           read a cvar, or set it (System.SetCVar) and read it back
--   mp_hold <profile> [every_h] [blend]  re-apply a profile every [every_h] game hours, 0 = off
--   mp_partial <A> <B> <C> [at] [blend_h] [blendC_h]  start a blend to C while A->B still runs
--   mp_shot [test|<game_min>|method|partial]  screenshots logged with time, phase and rain
--   mp_watch [sec]                   log game time, rain and clock state (paused, faked TOD,
--                                     time ratio, time jumps) every [sec] real seconds, 0 = off
--   mp_rain <value|off|steps> [..]   rain override spike (wh_env_RainIntensityOverride)
--   mp_look [snap|mark|diff|reset]   look cvars vs. graphics menu (spike 0.2)
--   mp_snd list|play|stop|rtpc|rtpcp  drizzle sound spike: vanilla ATL triggers on the player, RTPCs
--   mp_beat [sec=60]                 heartbeat for long play runs (real time, weather, rain, player, fps),
--                                     starts by itself on every game start / load; 0 = off
--   mp_note <text>                   your note + full state, screenshot after the shot delay
-- Everything goes to kcd.log with the tag [MoodyProbe]. The old mp_* names stay as console aliases.

MoodyProbe = MoodyProbe or MoodyWeatherProbe or {}
MoodyWeatherProbe = MoodyProbe   -- old name, kept for scripts that still call it
local P = MoodyProbe

-- Console command mp_<name>, plus the old name mp_<name> as an alias.
function P.Cmd(name, call, help)
	System.AddCCommand("mp_" .. name, "MoodyProbe." .. call, "MoodyProbe: " .. help)
	System.AddCCommand("mwp_" .. name, "MoodyProbe." .. call, "MoodyProbe: alias of mp_" .. name)
end

local CVARS = {
	"wh_env_WeatherUpdateEnabled", "wh_env_RandomPresetDelay", "wh_env_debugTod",
	"wh_env_RainCurrentAmount", "wh_env_RainIntensityOverride", "wh_env_DisableRainController",
	"wh_env_RainThreshold",
}

-- Every line also lands in the in-game console, which cuts long lines off instead of wrapping (about 123
-- characters at 2560x1440, fewer at lower resolutions; measured 2026-12-03). So lines
-- longer than CONSOLE_COLS (tag included) are wrapped at a space; continuation lines are indented two more.
local CONSOLE_COLS = 80
local TAG = "[MoodyProbe] "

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

local function call(fn, ...)
	if type(fn) ~= "function" then return false, "missing" end
	return pcall(fn, ...)
end

local function keysOf(t)
	local out = {}
	local ok = pcall(function()
		for k, v in pairs(t) do out[#out + 1] = tostring(k) .. ":" .. type(v) end
	end)
	if not ok then return nil end
	table.sort(out)
	return out
end

local function dumpTable(name, t)
	log("%s: type=%s", name, type(t))
	if t == nil then return end
	local keys = keysOf(t)
	if keys then log("%s keys (%d): %s", name, #keys, table.concat(keys, ", ")) end
	local okMt, mt = pcall(getmetatable, t)
	if okMt and type(mt) == "table" then
		local mk = keysOf(mt)
		if mk then log("%s metatable (%d): %s", name, #mk, table.concat(mk, ", ")) end
		if type(mt.__index) == "table" then
			local ik = keysOf(mt.__index)
			if ik then log("%s __index (%d): %s", name, #ik, table.concat(ik, ", ")) end
		end
	end
end

local function gameTime()
	local okH, h = call(Calendar and Calendar.GetWorldHourOfDay)
	local okD, d = call(Calendar and Calendar.GetWorldDay)
	return okD and tonumber(d) or -1, okH and tonumber(h) or -1
end

-- vanilla profile names (mission_mission0.xml, all three levels; see docs/FINDINGS.md §4)
local KNOWN = {}
for n in ([[cloudless_sunny cloudless_sunny_B semicloudy_clear semicloudy_clear_B
	cloudy_no_rain cloudy_no_rain_B cloudy_no_rain_C cloudy_frequent_showers cloudy_frequent_showers_B
	summer_overcast summer_overcast_B summer_overcast_C summer_overcast_B_no_rain
	foggy_drizzly foggy_drizzly_B foggy_storm foggy_storm_B foggy_storm_no_rain]]):gmatch("%S+") do
	KNOWN[n] = true
end

-- clock state: paused / faked time of day / time ratio (quest-detection candidates)
local function clockState()
	local C = Calendar
	local okP, paused = call(C and C.IsWorldTimePaused)
	local okF, faked = call(C and C.IsFakedTimeOfDay)
	local okR, ratio = call(C and C.GetWorldTimeRatio)
	return string.format("paused %s | fake %s | ratio %s",
		okP and tostring(paused) or "?", okF and tostring(faked) or "?",
		okR and tostring(ratio) or "?")
end

local function rain()
	local ok, r = call(EnvironmentModule and EnvironmentModule.GetRainIntensity)
	return ok and tonumber(r) or -1
end

function P.Dump()
	dumpTable("EnvironmentModule", EnvironmentModule)
	dumpTable("Calendar", Calendar)
	for _, c in ipairs(CVARS) do
		local ok, v = pcall(System.GetCVar, c)
		log("cvar %s = %s", c, ok and tostring(v) or "?")
	end
	local d, h = gameTime()
	log("now: day %d, %.2f h, rain %.3f", d, h, rain())
end

local function words(line)
	local out = {}
	-- the console hands %line over wrapped in double quotes: "foggy_storm 1"
	for w in tostring(line or ""):gsub('"', ""):gmatch("[^%s]+") do
		if not w:match("^%%") then out[#out + 1] = w end
	end
	return out
end

local function toBool(s, default)
	if s == nil or s == "" then return default end
	s = tostring(s):lower()
	return not (s == "0" or s == "false" or s == "no")
end

local function toNum(s, default)
	local n = tonumber(s)
	if n == nil then return default end
	return n
end

function P.SetLine(line)
	local a = words(line)
	P.Set(a[1], a[2], a[3], a[4])
end

function P.Set(name, blend, force, rebuild)
	if not name or name == "" then
		log("Usage: mp_set <profile> [blend=0] [force=1] [rebuild=1]")
		return
	end
	blend = toNum(blend, 0)
	force = toBool(force, true)
	rebuild = toBool(rebuild, true)
	local em = EnvironmentModule
	if em == nil then log("ERROR: EnvironmentModule is nil"); return end
	local d, h = gameTime()
	if not KNOWN[name] and not name:match("^q_") then
		log("WARNING: '%s' is not a known profile, the game silently ignores unknown names", name)
	end
	log("Set '%s' blend=%s force=%s rebuild=%s (day %d, %.2f h, rain before %.3f | %s)",
		name, tostring(blend), tostring(force), tostring(rebuild), d, h, rain(), clockState())
	local ok, r1, r2 = call(em.BlendTimeOfDay, name, blend, force)
	log("BlendTimeOfDay (dot call): ok=%s ret=%s %s", tostring(ok), tostring(r1), tostring(r2))
	if not ok then
		local ok2, e2 = call(em.BlendTimeOfDay, em, name, blend, force)
		log("BlendTimeOfDay (colon call): ok=%s ret=%s", tostring(ok2), tostring(e2))
	end
	if rebuild then
		local okR, eR = call(em.RebuildClouds)
		log("RebuildClouds: ok=%s ret=%s", tostring(okR), tostring(eR))
	end
	Script.SetTimer(5000, function()
		local d2, h2 = gameTime()
		log("5s after Set '%s': day %d, %.2f h, rain %.3f", name, d2, h2, rain())
	end)
end

local function watchTick()
	local w = P.watch
	if not w then return end
	local d, h = gameTime()
	local r = rain()
	local okA, amt = pcall(System.GetCVar, "wh_env_RainCurrentAmount")
	local okD, delay = pcall(System.GetCVar, "wh_env_RandomPresetDelay")
	local mark = ""
	if w.lastRain and math.abs(r - w.lastRain) > 0.05 then mark = "  <- rain changes" end
	if w.lastHour and h >= 0 and w.lastHour >= 0 and h < w.lastHour then mark = mark .. "  <- new day" end
	-- normal ratio ~15: 10 real s ~ 0.04 game h; skip ~0.14 h; far beyond that = jump (cutscene/quest)
	if w.lastDay and d >= 0 and h >= 0 then
		local dt = (d - w.lastDay) * 24 + (h - w.lastHour)
		if dt > w.sec * 0.05 then mark = mark .. string.format("  <- time jump %.2f h", dt) end
	end
	log("watch day %d %.2f h | rain %.3f | RainCurrentAmount %s | PresetDelay %s | %s%s",
		d, h, r, okA and tostring(amt) or "?", okD and tostring(delay) or "?", clockState(), mark)
	w.lastRain, w.lastHour, w.lastDay = r, h, d
	w.timer = Script.SetTimer(w.sec * 1000, watchTick)
end

function P.Watch(sec)
	sec = tonumber(words(sec)[1]) or 10
	if P.watch then
		if P.watch.timer then Script.KillTimer(P.watch.timer) end
		P.watch = nil
	end
	if sec <= 0 then log("watch off"); return end
	P.watch = { sec = sec }
	P.watch.timer = Script.SetTimer(0, watchTick)
	log("watch on, every %.1fs", sec)
end

-- mp_hold <profile> [every_h=1] [blend=3600]: re-apply a profile every [every_h] game hours
-- (spike 1.0b: does re-applying keep vanilla's own profile change away? 0 / no args = off)
local function worldHours()
	local d, h = gameTime()
	if d < 0 or h < 0 then return nil end
	return d * 24 + h
end

local function holdApply(reason)
	local hd = P.hold
	local okB, eB = call(EnvironmentModule and EnvironmentModule.BlendTimeOfDay, hd.name, hd.blend, false)
	hd.lastAt = worldHours()
	local d, h = gameTime()
	log("hold %s '%s' (blend %s) ok=%s ret=%s | day %d %.2f h | rain %.3f | %s",
		reason, hd.name, tostring(hd.blend), tostring(okB), tostring(eB), d, h, rain(), clockState())
end

local function holdTick()
	local hd = P.hold
	if not hd then return end
	local now = worldHours()
	if now and hd.lastAt and (now - hd.lastAt >= hd.every or now < hd.lastAt) then holdApply("again") end
	hd.timer = Script.SetTimer(5000, holdTick)
end

function P.HoldLine(line)
	local a = words(line)
	if P.hold then
		if P.hold.timer then Script.KillTimer(P.hold.timer) end
		P.hold = nil
	end
	if not a[1] or a[1] == "0" or a[1] == "off" then log("hold off"); return end
	if not KNOWN[a[1]] then log("WARNING: '%s' is not a known profile", a[1]) end
	P.hold = { name = a[1], every = toNum(a[2], 1), blend = toNum(a[3], 3600) }
	holdApply("start")
	P.hold.timer = Script.SetTimer(5000, holdTick)
	log("hold on: '%s' every %.2f game hours", P.hold.name, P.hold.every)
end

-- mp_cvar <name> [value]: read a cvar, or set it via System.SetCVar and read it back
-- (spike 1.0: can mod Lua switch off vanilla's random roll via wh_env_RandomPresetDelay?)
function P.CVarLine(line)
	local a = words(line)
	local name, value = a[1], a[2]
	if not name then log("Usage: mp_cvar <name> [value]"); return end
	local okG, before = pcall(System.GetCVar, name)
	if value == nil then
		log("cvar %s = %s", name, okG and tostring(before) or "? (" .. tostring(before) .. ")")
		return
	end
	local okS, eS = pcall(System.SetCVar, name, tonumber(value) or value)
	local okA, after = pcall(System.GetCVar, name)
	log("cvar %s: before %s | SetCVar(%s) ok=%s ret=%s | after %s", name,
		okG and tostring(before) or "?", value, tostring(okS), tostring(eS), okA and tostring(after) or "?")
	if okA and tostring(after) ~= tostring(before) then
		log("cvar %s: change took effect (read-back)", name)
	else
		log("cvar %s: WARNING read-back unchanged, SetCVar probably blocked", name)
	end
end

-- mp_shot: screenshots for remote review (Saved Games\kingdomcome2\screenshots, or
-- <game>\USER\ScreenShots). Every shot is logged with a number, game time, phase and rain, so the
-- images can be matched to the log by order and file time.
--   mp_shot test        try both trigger methods 5 real s apart (check which one made a file)
--   mp_shot             one shot after the delay (time to close the console)
--   mp_shot now         one shot at once
--   mp_shot <min>       a shot every <min> game minutes (first one after the delay), 0 = off
--   mp_shot delay <s>   real seconds before a typed shot / test / series start (default 5)
--   mp_shot method <exec|cvar>   pick the trigger method (default exec)
--   mp_shot partial <0|1>        automatic shots during mp_partial (default 1)
P.shotMethod = P.shotMethod or "exec"
if P.shotPartial == nil then P.shotPartial = true end
P.shotDelay = P.shotDelay or 5
P.shotCount = P.shotCount or 0

-- os.date is not available in KCD2's Lua: CryEngine's System.GetLocalOSTime() (a table with hour, min,
-- sec) first, os.date as a fallback; "?" when neither works
local function realTime()
	local okT, t = pcall(System.GetLocalOSTime)
	if okT and type(t) == "table" and t.hour then
		return string.format("%02d:%02d:%02d", tonumber(t.hour) or 0, tonumber(t.min) or 0, tonumber(t.sec) or 0)
	end
	local ok, s = pcall(os.date, "%H:%M:%S")
	return ok and s or "?"
end

-- `r_GetScreenShot 1` is a one-shot capture command (saves the next frame), not a setting.
local function shoot(label, method)
	method = method or P.shotMethod
	local ok, err
	if method == "cvar" then
		ok, err = pcall(System.SetCVar, "r_GetScreenShot", 1)
	else
		ok, err = call(System.ExecuteCommand, "r_GetScreenShot 1")
	end
	P.shotCount = P.shotCount + 1
	local d, h = gameTime()
	log("shot #%d (%s) %s | ok=%s %s | real %s | day %d %.2f h | rain %.3f",
		P.shotCount, method, label or "", tostring(ok), ok and "" or tostring(err), realTime(), d, h, rain())
end
P.shoot = shoot

local function shotTick()
	local st = P.shots
	if not st then return end
	local now = worldHours()
	if now and (not st.lastAt or now - st.lastAt >= st.every or now < st.lastAt) then
		st.lastAt = now
		shoot("series")
	end
	st.timer = Script.SetTimer(2000, shotTick)
end

function P.ShotLine(line)
	local a = words(line)
	local cmd = a[1]
	local delayMs = math.floor(P.shotDelay * 1000)
	if cmd == "test" then
		log("shot test in %.0f s: close the console", P.shotDelay)
		Script.SetTimer(delayMs, function() shoot("test exec", "exec") end)
		Script.SetTimer(delayMs + 5000, function() shoot("test cvar", "cvar") end)
		return
	elseif cmd == "now" then
		shoot("now")
		return
	elseif cmd == "delay" then
		P.shotDelay = math.max(0, toNum(a[2], P.shotDelay))
		log("shot delay: %.0f s", P.shotDelay)
		return
	elseif cmd == "method" then
		if a[2] == "exec" or a[2] == "cvar" then P.shotMethod = a[2] end
		log("shot method: %s", P.shotMethod)
		return
	elseif cmd == "partial" then
		P.shotPartial = toBool(a[2], true)
		log("shot during mp_partial: %s", tostring(P.shotPartial))
		return
	end
	if P.shots then
		if P.shots.timer then Script.KillTimer(P.shots.timer) end
		P.shots = nil
	end
	local every = tonumber(cmd)
	if not cmd then
		log("shot in %.0f s: close the console", P.shotDelay)
		Script.SetTimer(delayMs, function() shoot("single") end)
		return
	end
	if not every or every <= 0 then log("shot series off"); return end
	P.shots = { every = every / 60 }
	P.shots.timer = Script.SetTimer(delayMs, shotTick)
	log("shot series on: every %.0f game minutes (method %s), first in %.0f s: close the console",
		every, P.shotMethod, P.shotDelay)
end

-- mp_partial <A> <B> <C> [at=0.5] [blend_h=1] [blendC_h=1]   (spike 2.8: partial blends)
-- Question: when a new blend starts while another one is still running, does the engine blend on
-- from the mixed state (then the director could mix profiles freely), or does it jump first?
--   1. A instantly (force + RebuildClouds), wait 0.1 game h
--   2. blend A -> B over blend_h game hours
--   3. after `at` of that blend, start a blend to C over blendC_h game hours
--   4. log rain + phase every 5 real s until C has finished (+0.25 h)
-- Watch the sky at step 3: a smooth turn = mixed state kept; a pop = it restarted from A or B.
-- Turn the director off first (mw_off), it would re-apply its own profile.
local function partialStop(why)
	local pt = P.partial
	if not pt then return end
	if pt.timer then Script.KillTimer(pt.timer) end
	P.partial = nil
	log("partial end (%s)", why)
end

local function partialBlend(name, hours, label)
	local okB, eB = call(EnvironmentModule and EnvironmentModule.BlendTimeOfDay, name, hours * 3600, false)
	local d, h = gameTime()
	log("partial >>> %s: '%s' blend %.2f h ok=%s ret=%s | day %d %.2f h | rain %.3f",
		label, name, hours, tostring(okB), tostring(eB), d, h, rain())
	if P.shotPartial then shoot("partial " .. label) end
end

local function partialTick()
	local pt = P.partial
	if not pt then return end
	local now = worldHours()
	if now then
		if pt.phase == "A" and now - pt.t0 >= 0.1 then
			pt.phase, pt.tB = "B", now
			partialBlend(pt.B, pt.blend, "Blend A->B")
		elseif pt.phase == "B" and now - pt.tB >= pt.at * pt.blend then
			pt.phase, pt.tC = "C", now
			partialBlend(pt.C, pt.blendC, string.format("switch to C at %.0f%%", pt.at * 100))
		elseif pt.phase == "C" and now - pt.tC >= pt.blendC + 0.25 then
			partialStop("C done")
			return
		end
		local prog = ""
		if pt.phase == "B" then prog = string.format("A->B %3.0f%%", 100 * (now - pt.tB) / pt.blend)
		elseif pt.phase == "C" then prog = string.format("->C %3.0f%%", 100 * (now - pt.tC) / pt.blendC) end
		if P.shotPartial and (not pt.shotAt or now - pt.shotAt >= 0.1) then
			pt.shotAt = now
			shoot("partial " .. pt.phase .. " " .. prog)
		end
		local okA, amt = pcall(System.GetCVar, "wh_env_RainCurrentAmount")
		local d, h = gameTime()
		log("partial %s %s | day %d %.2f h | rain %.3f | RainCurrentAmount %s",
			pt.phase, prog, d, h, rain(), okA and tostring(amt) or "?")
	end
	pt.timer = Script.SetTimer(5000, partialTick)
end

function P.PartialLine(line)
	local a = words(line)
	partialStop("restarted")
	if not a[1] or a[1] == "0" or a[1] == "off" then
		log("Usage: mp_partial <A> <B> <C> [at=0.5] [blend_h=1] [blendC_h=1], 0 = off")
		return
	end
	if not a[3] then log("Usage: mp_partial <A> <B> <C> [at=0.5] [blend_h=1] [blendC_h=1]"); return end
	for i = 1, 3 do
		if not KNOWN[a[i]] then log("ERROR: '%s' is not a known profile", a[i]); return end
	end
	local now = worldHours()
	if not now then log("ERROR: no game time"); return end
	P.partial = { A = a[1], B = a[2], C = a[3], at = toNum(a[4], 0.5), blend = toNum(a[5], 1),
		blendC = toNum(a[6], 1), phase = "A", t0 = now }
	local em = EnvironmentModule
	local okS = call(em and em.BlendTimeOfDay, a[1], 0, true)
	call(em and em.RebuildClouds)
	log("partial start: A '%s' at once (ok=%s), then A->B '%s' %.2f h, at %.0f%% to C '%s' %.2f h | %s",
		a[1], tostring(okS), a[2], P.partial.blend, P.partial.at * 100, a[3], P.partial.blendC, clockState())
	P.partial.timer = Script.SetTimer(5000, partialTick)
end

-- mp_rain (spike 0.4: wh_env_RainIntensityOverride, -1 = off)
-- Questions: (a) does GetRainIntensity() report the override? (b) do rain visuals, sound, MoodyRain
-- and wet surfaces follow small values (0.03-0.1)? (c) what happens when the weather sets rain while
-- the override is on? (d) does the override replace or add to engine rain?
--   mp_rain <value> [ramp_min=0]   set the override, optionally ramped over <ramp_min> game minutes
--   mp_rain off                    back to -1 at once, keep logging for 2 real minutes (decay)
--   mp_rain steps [hold_s=45]      RAIN_STEPS, then off; each held <hold_s> real s,
--                                   a screenshot 15 s into every step
-- Every 5 real s: target, cvar read-back, GetRainIntensity, RainCurrentAmount, game time.
-- Turn the director off first (mw_off) so it does not change the profile mid-test.
local RAIN_CVAR = "wh_env_RainIntensityOverride"
-- first run: 0.03 already showed light rain at once, so the low end is probed finer
local RAIN_STEPS = { 0.005, 0.01, 0.02, 0.03, 0.1, 0.35 }
local RAIN_TAIL_TICKS = 24 -- 2 real minutes of logging after "off"

local function rainCVar()
	local ok, v = pcall(System.GetCVar, RAIN_CVAR)
	return ok and tonumber(v) or nil, ok and tostring(v) or "?"
end

local function rainWrite(value)
	local okS, eS = pcall(System.SetCVar, RAIN_CVAR, value)
	local n, s = rainCVar()
	if not okS or not n or math.abs(n - value) > 0.0005 then
		log("rain: WARNING SetCVar(%s, %.3f) ok=%s ret=%s, read-back %s", RAIN_CVAR, value, tostring(okS), tostring(eS), s)
	end
	P.rainLast = value
end

local function rainStop(why)
	local rn = P.rain
	if not rn then return end
	if rn.timer then Script.KillTimer(rn.timer) end
	P.rain = nil
	if why then log("rain: monitor stopped (%s)", why) end
end

local function rainTick()
	local rn = P.rain
	if not rn then return end
	rn.timer = nil
	local now = worldHours()
	local label
	if rn.steps then
		local elapsed = (rn.ticks or 0) * 5
		local i = math.floor(elapsed / rn.hold) + 1
		if i ~= rn.stepIndex then
			rn.stepIndex, rn.shotDone = i, false
			if i <= #RAIN_STEPS then
				rainWrite(RAIN_STEPS[i])
				log("rain: step %d/%d -> %.3f", i, #RAIN_STEPS, RAIN_STEPS[i])
			elseif i == #RAIN_STEPS + 1 then
				rainWrite(-1)
				log("rain: steps done -> off (-1), logging the decay")
			end
		end
		if not rn.shotDone and elapsed - (i - 1) * rn.hold >= 15 then
			rn.shotDone = true
			shoot(i <= #RAIN_STEPS and string.format("rain step %.3f", RAIN_STEPS[i]) or "rain off")
		end
		if i > #RAIN_STEPS + 1 then rainStop("steps finished"); return end
		label = i <= #RAIN_STEPS and string.format("step %.3f", RAIN_STEPS[i]) or "off (decay)"
	elseif rn.tail then
		rn.tail = rn.tail - 1
		if rn.tail <= 0 then rainStop("decay logged"); return end
		label = "off (decay)"
	elseif rn.to then
		local v = rn.to
		if rn.dur > 0 and now then v = rn.from + (rn.to - rn.from) * math.min(1, math.max(0, (now - rn.t0) / rn.dur)) end
		if not P.rainLast or math.abs(v - P.rainLast) >= 0.001 then rainWrite(v) end
		label = string.format("target %.3f", v)
	end
	rn.ticks = (rn.ticks or 0) + 1
	local _, cv = rainCVar()
	local okA, amt = pcall(System.GetCVar, "wh_env_RainCurrentAmount")
	local d, h = gameTime()
	log("rain %s | cvar %s | GetRainIntensity %.3f | RainCurrentAmount %s | day %d %.2f h",
		label or "?", cv, rain(), okA and tostring(amt) or "?", d, h)
	rn.timer = Script.SetTimer(5000, rainTick)
end

function P.RainLine(line)
	local a = words(line)
	local cmd = a[1]
	rainStop()
	local _, before = rainCVar()
	if cmd == "steps" then
		P.rain = { steps = true, hold = math.max(20, toNum(a[2], 45)) }
		local list = {}
		for i, v in ipairs(RAIN_STEPS) do list[i] = tostring(v) end
		log("rain: steps %s off, %.0f real s each (cvar before %s, rain %.3f) | %s",
			table.concat(list, " "), P.rain.hold, before, rain(), clockState())
	elseif cmd == "off" or cmd == "-1" then
		rainWrite(-1)
		P.rain = { tail = RAIN_TAIL_TICKS }
		log("rain: off (-1, was %s), logging the decay for 2 real minutes", before)
	elseif tonumber(cmd) then
		local to = tonumber(cmd)
		local cur = tonumber(before)
		local from = (cur and cur >= 0) and cur or math.max(0, rain())
		P.rain = { to = to, from = from, dur = toNum(a[2], 0) / 60, t0 = worldHours() }
		log("rain: override %.3f -> %.3f over %.0f game min (cvar before %s, rain %.3f) | %s",
			from, to, P.rain.dur * 60, before, rain(), clockState())
	else
		log("Usage: mp_rain <value> [ramp_min=0] | off | steps [hold_s=45]\n  cvar now %s, rain %.3f", before, rain())
		return
	end
	P.rain.timer = Script.SetTimer(0, rainTick)
end

-- mp_look (spike 0.2: what do the graphics menu and presets reset?)
-- The menu presets (Engine.pak Config/CVarGroups/sys_spec_*.cfg) only list quality cvars; this
-- checks in game whether a menu change also touches the look cvars the atmosphere module would
-- write. QUALITY cvars are only read (to see that the menu did change something), never written.
--   mp_look            log every cvar (snapshot); missing ones show as "?"
--   mp_look mark       write each LOOK_MARK cvar to its value at the first mark x 1.1 (remembered)
--   mp_look diff       compare with the remembered base and marks: kept / reset to base / other
--   mp_look reset      write the remembered base values back
--   mp_look watch [sec=2]   log every change of look, quality and cutscene cvars (spike 0.3), 0 = off
--   mp_look series <cvar> <v1> [v2 ..]   base, then each value for 8 real s with a screenshot at 5 s,
--                       then the base again (look checks)
local LOOK_MARK = {
	"e_svoTI_SkyColorMultiplier", "e_svoTI_Saturation", "e_svoTI_DiffuseAmplifier",
	"e_svoTI_SpecularAmplifier", "e_svoTI_InjectionMultiplier", "e_svoTI_PropagationBooster",
	"e_svoTI_Troposphere_Brightness", "e_WindBendingStrength",
}
local LOOK_READ = {
	"e_svoTI_Active", "e_svoTI_IntegrationMode", "e_svoTI_DiffuseBias", "e_svoTI_SkyLightBottomMultiplier",
	"e_svoTI_PointLightsMultiplier", "e_svoTI_Troposphere_Active", "e_svoTI_Troposphere_Density",
	"e_svoTI_Troposphere_Ground_Height", "e_Wind", "wh_env_RainIntensityOverride",
}
local QUALITY = {
	"sys_spec", "sys_spec_GlobalIllumination", "sys_spec_VolumetricEffects", "e_svoTI_LowSpecMode",
	"e_svoTI_Reflect_Vox_Max", "e_svoTI_ConeMaxLength", "e_svoTI_NumberOfBounces",
	"r_VolumetricFogTexDepth", "r_VolumetricFogSample", "r_VolumetricFogShadow", "r_VolumetricClouds",
}

-- cvars Config/CVarOverrides/Cutscene.cfg sets (spike 0.3: does a cutscene show up in them?)
local CUTSCENE = {
	"sys_MaxFPS", "r_ShadowPoolBudgetPerFrameWH", "wh_ca_ClothBudgetMaxFramesToSkip", "ca_AnimationLODs",
	"e_SkipInFrustumOptimizationWH", "r_ShadowCastingLightsBudgetWH",
}

local function cvarRead(name)
	local ok, v = pcall(System.GetCVar, name)
	if not ok or v == nil then return nil, "?" end
	return tonumber(v), tostring(v)
end

-- mp_look watch [sec=2]: log every change of the look, quality and cutscene cvars (spike 0.3)
local function lookWatchTick()
	local w = P.lookWatch
	if not w then return end
	w.timer = nil
	local d, h = gameTime()
	for _, list in ipairs({ LOOK_MARK, LOOK_READ, QUALITY, CUTSCENE }) do
		for _, n in ipairs(list) do
			local _, s = cvarRead(n)
			if w.last[n] ~= nil and w.last[n] ~= s then
				log("look watch day %d %.2f h | %s %s -> %s | rain %.3f | %s", d, h, n, w.last[n], s, rain(), clockState())
			end
			w.last[n] = s
		end
	end
	w.timer = Script.SetTimer(w.sec * 1000, lookWatchTick)
end

-- mp_look series <cvar> <v1> [v2 ..]: hold each value 8 real s, screenshot after 5 s, then
-- restore the value from before the series (look checks such as the sign of SkyColorMultiplier)
local function lookSeriesTick()
	local sr = P.lookSeries
	if not sr then return end
	sr.timer = nil
	sr.t = sr.t + 1
	local i = math.floor(sr.t / 8) + 1 -- 1 s ticks, 8 s per value
	if i > #sr.values then
		pcall(System.SetCVar, sr.name, sr.orig)
		local _, s = cvarRead(sr.name)
		log("look series %s done, restored %s (read-back %s)", sr.name, tostring(sr.orig), s)
		P.lookSeries = nil
		return
	end
	local v = sr.values[i]
	if sr.t % 8 == 0 then
		pcall(System.SetCVar, sr.name, v)
		local _, s = cvarRead(sr.name)
		log("look series %s step %d/%d = %s (read-back %s)", sr.name, i, #sr.values, tostring(v), s)
	elseif sr.t % 8 == 5 then
		shoot(string.format("series %s = %s", sr.name, tostring(v)))
	end
	sr.timer = Script.SetTimer(1000, lookSeriesTick)
end

local function lookSnap(tag)
	for _, group in ipairs({ { "look*", LOOK_MARK }, { "look", LOOK_READ }, { "quality", QUALITY } }) do
		local parts = {}
		for _, n in ipairs(group[2]) do
			local _, s = cvarRead(n)
			parts[#parts + 1] = n .. "=" .. s
		end
		log("look %s [%s] %s", tag, group[1], table.concat(parts, " "))
	end
end

function P.LookLine(line)
	local a = words(line)
	local cmd = a[1]
	P.lookBase = P.lookBase or {}
	P.lookMark = P.lookMark or {}
	if cmd == nil or cmd == "" or cmd == "snap" then
		lookSnap("snapshot")
	elseif cmd == "mark" then
		for _, n in ipairs(LOOK_MARK) do
			local v = cvarRead(n)
			if v then
				if P.lookBase[n] == nil then P.lookBase[n] = v end
				local m = P.lookBase[n] * 1.1
				if m == 0 then m = 0.05 end
				local okS, eS = pcall(System.SetCVar, n, m)
				local back, s = cvarRead(n)
				local written = back and math.abs(back - m) < 0.0005
				P.lookMark[n] = written and back or nil
				log("look mark %s: base %s -> %.4f | ok=%s ret=%s | read-back %s%s", n, tostring(P.lookBase[n]), m,
					tostring(okS), tostring(eS), s, written and "" or "  WARNING not written (cheat-protected?)")
			else
				log("look mark %s: missing, skipped", n)
			end
		end
	elseif cmd == "diff" then
		local kept, reset, other = 0, 0, 0
		for _, n in ipairs(LOOK_MARK) do
			local v, s = cvarRead(n)
			local b, m = P.lookBase[n], P.lookMark[n]
			local state
			if m == nil then state = "not marked"
			elseif v and math.abs(v - m) < 0.0005 then state = "kept (mark)"; kept = kept + 1
			elseif v and b and math.abs(v - b) < 0.0005 then state = "RESET to base"; reset = reset + 1
			else state = "OTHER value"; other = other + 1 end
			log("look diff %s = %s (base %s, mark %s): %s", n, s, tostring(b), tostring(m), state)
		end
		log("look diff: %d kept, %d reset to base, %d other", kept, reset, other)
		lookSnap("now")
	elseif cmd == "reset" then
		for n, b in pairs(P.lookBase) do
			local okS = pcall(System.SetCVar, n, b)
			local _, s = cvarRead(n)
			log("look reset %s -> %s (ok=%s, read-back %s)", n, tostring(b), tostring(okS), s)
		end
		P.lookMark = {}
	elseif cmd == "watch" then
		if P.lookWatch and P.lookWatch.timer then Script.KillTimer(P.lookWatch.timer) end
		P.lookWatch = nil
		local sec = toNum(a[2], 2)
		if sec <= 0 then log("look watch off"); return end
		P.lookWatch = { sec = sec, last = {} }
		lookSnap("watch start")
		local _, s = cvarRead("sys_MaxFPS")
		log("look watch on, every %.0f s, changes only (sys_MaxFPS now %s)", sec, s)
		P.lookWatch.timer = Script.SetTimer(0, lookWatchTick)
	elseif cmd == "series" then
		if P.lookSeries and P.lookSeries.timer then Script.KillTimer(P.lookSeries.timer) end
		local name = a[2]
		local orig = name and cvarRead(name)
		if not orig then log("Usage: mp_look series <cvar> <v1> [v2 ..] (existing numeric cvar)"); return end
		local values = {}
		for i = 3, #a do values[#values + 1] = tonumber(a[i]) end
		if #values == 0 then log("Usage: mp_look series <cvar> <v1> [v2 ..]"); return end
		-- first value after 8 s so the console can be closed; the base is shot first for reference
		table.insert(values, 1, orig)
		P.lookSeries = { name = name, orig = orig, values = values, t = -1 }
		log("look series %s: base %s, then %d values, 8 real s each, screenshot after 5 s (close the console)",
			name, tostring(orig), #values - 1)
		P.lookSeries.timer = Script.SetTimer(1000, lookSeriesTick)
	else
		log("Usage: mp_look snap | mark | diff | reset | watch [sec]\n  mp_look series <cvar> <v1> [v2 ..]")
	end
end

P.Cmd("look", "LookLine('%line')", "[snap|mark|diff|reset] look cvars vs. graphics menu (spike 0.2)")
P.Cmd("rain", "RainLine('%line')", "<value> [ramp_min] | off | steps [hold_s] rain override spike")
P.Cmd("shot", "ShotLine('%line')", "[now|test|<game_min>|delay <s>|method exec|cvar|partial 0|1] screenshots after a delay (default 5 s), 0 = off")
P.Cmd("partial", "PartialLine('%line')", "<A> <B> <C> [at=0.5] [blend_h=1] [blendC_h=1] partial blend spike, 0 = off")
P.Cmd("dump", "Dump()", "EnvironmentModule/Calendar API + weather cvars")
P.Cmd("hold", "HoldLine('%line')", "<profile> [every_h=1] [blend=3600] re-apply a profile, 0 = off")
P.Cmd("cvar", "CVarLine('%line')", "<cvar> [value] read or set a cvar")
P.Cmd("set", "SetLine('%line')", "<profile> [blend] [force] [rebuild]")
P.Cmd("watch", "Watch('%line')", "log game time + rain every [sec], 0 = off")
log("loaded: mp_dump, mp_set, mp_watch, mp_cvar, mp_hold, mp_partial, mp_shot, mp_rain, mp_look (old names mwp_* still work)")

-- mp_snd: drizzle sound spike (FMOD events behind ATL triggers; can a drizzle get its own sound?).
--   mp_snd list                        resolve candidate trigger / RTPC ids, player + aux proxy
--   mp_snd play <trigger>              execute an ATL trigger on the player (follows the player)
--   mp_snd stop [trigger]              stop one or all triggers started with play
--   mp_snd rtpc <name> <v> [hold_s]    global RTPC (Sound.SetAudioRtpcValue); hold = re-set every 0.5 s
--   mp_snd rtpcp <name> <v> [hold_s]   RTPC on the player's audio proxy (for triggers started with play)
--   mp_snd occl Ignore|SingleRay|MultiRay  obstruction/occlusion ray mode of the player's audio proxy
--   mp_snd offset <x> <y> <z>          move the player's audio proxy (entity space, metres)
-- Trigger / RTPC names: Data\IPL_GameData.pak -> Libs/GameAudio/*.xml.
do
	local P = MoodyProbe
	local function slog(fmt, ...)
		local ok, msg = pcall(string.format, fmt, ...)
		emit(ok and msg or tostring(fmt))
	end
	local function scall(fn, ...)
		if type(fn) ~= "function" then return false, "missing" end
		return pcall(fn, ...)
	end
	local function swords(line)
		local out = {}
		for w in tostring(line or ""):gsub('"', ""):gmatch("[^%s]+") do
			if not w:match("^%%") then out[#out + 1] = w end
		end
		return out
	end

	local CANDIDATES = {
		"rain", "cin_rain_general", "cin_rain_monastery_low", "cin_rain_monastery_med",
		"cin_rain_monasteryroom_low", "a_l_rain_inside_tent", "a_l_rain_inside_barn",
		"a_l_cave_dripping", "f_water_drops", "cin_m4890k_bgL_rainlight_01",
		"cin_m4890k_bgL_dripping_01", "cin_m4860_Bg_Lst_rain_03", "cin_m4870k_bg_stL_rain_01",
		"cin_m0250t_rainA_01", "cin_s9055r_rainDropsST_01",
	}

	local function sPlayer()
		local p = player or g_localActor
		if p == nil and System.GetEntityByName then p = System.GetEntityByName("dude") end
		return p
	end
	local function sProxy(p)
		local ok, id = scall(p and p.GetDefaultAuxAudioProxyID, p)
		return ok and id or nil
	end

	P.snd = P.snd or { playing = {} }

	local function rtpcSet(name, value, onPlayer)
		local okId, id = scall(Sound and Sound.GetAudioRtpcID, name)
		if not okId or id == nil then return false, "unknown rtpc" end
		if onPlayer then
			local p = sPlayer()
			return scall(p and p.SetAudioRtpcValue, p, id, value, sProxy(p))
		end
		return scall(Sound.SetAudioRtpcValue, id, value)
	end

	local function holdStop()
		local h = P.snd.hold
		if h and h.timer then Script.KillTimer(h.timer) end
		P.snd.hold = nil
	end

	local function holdTick()
		local h = P.snd.hold
		if not h then return end
		rtpcSet(h.name, h.value, h.onPlayer)
		h.left = h.left - 0.5
		if h.left <= 0 then
			slog("snd rtpc %s hold ended (%.2f)", h.name, h.value)
			P.snd.hold = nil
			return
		end
		h.timer = Script.SetTimer(500, holdTick)
	end

	function P.SndLine(line)
		local a = swords(line)
		local cmd = (a[1] or ""):lower()
		if cmd == "list" then
			for _, n in ipairs(CANDIDATES) do
				local ok, id = scall(Sound and Sound.GetAudioTriggerID, n)
				slog("snd trigger %-32s id %s", n, ok and tostring(id) or "error")
			end
			for _, n in ipairs({ "rain_intensity", "rain_probability", "puddles_amount", "wind_velocity", "daytime" }) do
				local ok, id = scall(Sound and Sound.GetAudioRtpcID, n)
				slog("snd rtpc %-20s id %s", n, ok and tostring(id) or "error")
			end
			local p = sPlayer()
			slog("snd player %s, aux proxy %s", tostring(p and p.GetName and p:GetName() or p), tostring(sProxy(p)))
		elseif cmd == "play" and a[2] then
			local okId, id = scall(Sound and Sound.GetAudioTriggerID, a[2])
			if not okId or id == nil then slog("snd play %s: unknown trigger", a[2]); return end
			local p = sPlayer()
			local ok, err = scall(p and p.ExecuteAudioTrigger, p, id, sProxy(p))
			if ok then P.snd.playing[a[2]] = id end
			slog("snd play %s (id %s) on player: %s", a[2], tostring(id), ok and "ok" or tostring(err))
		elseif cmd == "stop" then
			local p = sPlayer()
			for n, id in pairs(P.snd.playing) do
				if not a[2] or a[2] == n then
					local ok, err = scall(p and p.StopAudioTrigger, p, id, sProxy(p))
					slog("snd stop %s: %s", n, ok and "ok" or tostring(err))
					P.snd.playing[n] = nil
				end
			end
		elseif (cmd == "rtpc" or cmd == "rtpcp") and a[2] and tonumber(a[3]) then
			holdStop()
			local onPlayer = cmd == "rtpcp"
			local v = tonumber(a[3])
			local ok, err = rtpcSet(a[2], v, onPlayer)
			slog("snd rtpc (%s) %s = %s: %s", onPlayer and "player" or "global", a[2], a[3], ok and "ok" or tostring(err))
			local hold = tonumber(a[4]) or 0
			if ok and hold > 0 then
				P.snd.hold = { name = a[2], value = v, onPlayer = onPlayer, left = hold }
				P.snd.hold.timer = Script.SetTimer(500, holdTick)
				slog("snd rtpc %s held for %.0f s (re-set every 0.5 s)", a[2], hold)
			end
		elseif cmd == "occl" and a[2] then
			-- obstruction/occlusion ray mode of the player's aux proxy: Ignore | SingleRay | MultiRay
			local okS, sw = scall(Sound and Sound.GetAudioSwitchID, "ObstrOcclCalcType")
			local okT, st = scall(Sound and Sound.GetAudioSwitchStateID, sw, a[2])
			local p = sPlayer()
			local ok, err = false, "no switch/state"
			if okS and okT and sw ~= nil and st ~= nil then
				ok, err = scall(p and p.SetAudioSwitchState, p, sw, st, sProxy(p))
			end
			slog("snd occl %s on player proxy: %s", a[2], ok and "ok" or tostring(err))
		elseif cmd == "offset" and tonumber(a[2]) and tonumber(a[3]) and tonumber(a[4]) then
			-- move the player's aux proxy (metres, entity space), e.g. 0 0 1.7 = head height
			local p = sPlayer()
			local v = { x = tonumber(a[2]), y = tonumber(a[3]), z = tonumber(a[4]) }
			local ok, err = scall(p and p.SetAudioProxyOffset, p, v, sProxy(p))
			slog("snd offset %.2f %.2f %.2f on player proxy: %s", v.x, v.y, v.z, ok and "ok" or tostring(err))
		else
			slog("Usage: mp_snd <verb>, verbs:\n  list\n  play <trigger>\n  stop [trigger]\n  rtpc <name> <v> [hold_s]\n"
				.. "  rtpcp <name> <v> [hold_s]\n  occl Ignore|SingleRay|MultiRay\n  offset <x> <y> <z>")
		end
	end

	P.Cmd("snd", "SndLine('%line')", "list | play <trigger> | stop [trigger] | rtpc|rtpcp <name> <value> [hold_s] drizzle sound spike")
	slog("loaded: mp_snd")
end

-- Session log for long play runs: a heartbeat line every [sec] real seconds (started automatically on every
-- OnGameplayStarted, timers die on a load) and mp_note for marking a moment. Every line carries the real
-- time, so "it crashed at 14:20" / "I saw X" can be matched to the weather and rain state in kcd.log.
--   mp_beat [sec=60]     heartbeat interval, 0 = off
--   mp_note <text>       your note + full state now, and a screenshot after the shot delay (close the console)
P.beatSec = P.beatSec or 60
P.noteCount = P.noteCount or 0
P.ft = P.ft or {}

local function playerPos()
	local p = player or g_localActor
	if not p then return nil end
	local ok, pos = pcall(p.GetPos, p)
	if ok and pos then return pos end
	return nil
end

local function isIndoors()
	local X = XGenAIModule
	local pos = playerPos()
	if not pos or not X or type(X.IsPointInAreaWithLabel) ~= "function" then return "?" end
	local ok, r = pcall(X.IsPointInAreaWithLabel, pos, "interior")
	if not ok then return "?" end
	return (r == true or r == 1) and "indoors" or "outdoors"
end

local function pitch()
	local ok, d = pcall(System.GetViewCameraDir)
	if not ok or not d then return 0 end
	return math.deg(math.asin(math.max(-1, math.min(1, d.z))))
end

-- frame time samples (rendered frames; generated frames do not count), every 0.5 real s
local function ftTick()
	local ok, dt = pcall(System.GetFrameTime)
	if ok and type(dt) == "number" and dt > 0 then
		local s = P.ft
		s[#s + 1] = dt
		if #s > 240 then table.remove(s, 1) end
	end
	P.ftTimer = Script.SetTimer(500, ftTick)
end

local function fpsText()
	local s = P.ft
	if #s == 0 then return "fps ?" end
	local sum, worst = 0, 0
	for _, v in ipairs(s) do sum = sum + v; if v > worst then worst = v end end
	local mean = sum / #s
	P.ft = {}
	return string.format("fps %.0f (worst frame %.0f ms)", 1 / mean, worst * 1000)
end

-- one line with everything needed to place a moment: real time, game time, weather, rain, player
local function stateText()
	local d, h = gameTime()
	local okO, ov = pcall(System.GetCVar, "wh_env_RainIntensityOverride")
	local r = rain()
	local mw = MoodyWeather and MoodyWeather.s
	local dir = "director -"
	if type(mw) == "table" then
		dir = string.format("director %s, profile %s, situation %s, drizzle %s",
			mw.enabled == false and "off" or "on", tostring(mw.profile or "?"), tostring(mw.regime or "?"),
			mw.drizzleOn and string.format("on %.3f", tonumber(mw.dzLast) or 0) or "off")
	end
	local pos = playerPos()
	return string.format("real %s | day %d %05.2f h | %s | rain %.3f (MoodyRain p1.y %.2f), override %s | %s | %s | pos %s | pitch %+.0f deg | %s",
		realTime(), d, h, clockState(), r, r * 8, okO and tostring(ov) or "?", dir, isIndoors(),
		pos and string.format("%.0f,%.0f,%.0f", pos.x, pos.y, pos.z) or "?", pitch(), fpsText())
end

local function beatTick()
	log("BEAT %s", stateText())
	P.beatTimer = Script.SetTimer(math.floor(P.beatSec * 1000), beatTick)
end

local function beatStart(reason)
	if P.beatTimer then Script.KillTimer(P.beatTimer); P.beatTimer = nil end
	if P.ftTimer then Script.KillTimer(P.ftTimer); P.ftTimer = nil end
	if P.beatSec <= 0 then log("beat off"); return end
	P.ft = {}
	P.ftTimer = Script.SetTimer(500, ftTick)
	P.beatTimer = Script.SetTimer(math.floor(P.beatSec * 1000), beatTick)
	log("beat on (%s), every %.0f s | %s", reason, P.beatSec, stateText())
end

function P.BeatLine(line)
	local a = words(line)
	P.beatSec = math.max(0, toNum(a[1], 60))
	beatStart("mp_beat")
end

function P.NoteLine(line)
	local text = tostring(line or ""):gsub('"', ""):gsub("^%s+", ""):gsub("%s+$", "")
	if text == "" or text:match("^%%line") then log("Usage: mp_note <text>"); return end
	P.noteCount = P.noteCount + 1
	local n = P.noteCount
	log("NOTE #%d: %s", n, text)
	log("NOTE #%d state: %s", n, stateText())
	local delay = P.shotDelay or 5
	log("NOTE #%d: screenshot in %.0f s, close the console", n, delay)
	Script.SetTimer(math.floor(delay * 1000), function()
		if P.shoot then P.shoot("note #" .. n) end
	end)
end

function P:OnGameplayStarted()
	beatStart("gameplay started")
end

pcall(UIAction.RegisterEventSystemListener, P, "System", "OnGameplayStarted", "OnGameplayStarted")
P.Cmd("beat", "BeatLine('%line')", "[sec=60] heartbeat with real time, weather, rain, player, fps; 0 = off")
P.Cmd("note", "NoteLine('%line')", "<text> note with the full state now + a screenshot after the shot delay")
if gameTime() >= 0 then beatStart("mod loaded") end
log("loaded: mp_beat, mp_note")
