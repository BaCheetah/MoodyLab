-- MoodyWeatherProbe: Phase-0 test tool for MoodyWeather (local dev tool).
-- Questions it answers:
--   1. Can mod Lua call EnvironmentModule.BlendTimeOfDay directly (no "#", no -devmode)?
--   2. What does the EnvironmentModule Lua table expose (is there a getter for the active profile)?
--   3. How does vanilla weather behave over time (rain intensity log)?
-- Commands (console):
--   mwp_dump                          list EnvironmentModule/Calendar functions + weather cvars
--   mwp_set <profile> [blend] [force] [rebuild]
--                                     call EnvironmentModule.BlendTimeOfDay directly
--                                     defaults: blend 0, force 1, rebuild 1
--   mwp_watch [sec]                   log game time + rain every [sec] real seconds, 0 = off
-- Everything goes to kcd.log with the tag [MWProbe].

MoodyWeatherProbe = MoodyWeatherProbe or {}
local P = MoodyWeatherProbe

local CVARS = {
	"wh_env_WeatherUpdateEnabled", "wh_env_RandomPresetDelay", "wh_env_debugTod",
	"wh_env_RainCurrentAmount", "wh_env_RainIntensityOverride", "wh_env_DisableRainController",
	"wh_env_RainThreshold",
}

local function log(fmt, ...)
	local ok, msg = pcall(string.format, fmt, ...)
	System.LogAlways("[MWProbe] " .. (ok and msg or tostring(fmt)))
end

local function call(fn, ...)
	if type(fn) ~= "function" then return false, "nicht vorhanden" end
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
	log("jetzt: Tag %d, %.2f h, Regen %.3f", d, h, rain())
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
		log("Nutzung: mwp_set <profil> [blend=0] [force=1] [rebuild=1]")
		return
	end
	blend = toNum(blend, 0)
	force = toBool(force, true)
	rebuild = toBool(rebuild, true)
	local em = EnvironmentModule
	if em == nil then log("FEHLER: EnvironmentModule ist nil"); return end
	local d, h = gameTime()
	log("Set '%s' blend=%s force=%s rebuild=%s (Tag %d, %.2f h, Regen vorher %.3f)",
		name, tostring(blend), tostring(force), tostring(rebuild), d, h, rain())
	local ok, r1, r2 = call(em.BlendTimeOfDay, name, blend, force)
	log("BlendTimeOfDay (Punkt-Aufruf): ok=%s ret=%s %s", tostring(ok), tostring(r1), tostring(r2))
	if not ok then
		local ok2, e2 = call(em.BlendTimeOfDay, em, name, blend, force)
		log("BlendTimeOfDay (Doppelpunkt-Aufruf): ok=%s ret=%s", tostring(ok2), tostring(e2))
	end
	if rebuild then
		local okR, eR = call(em.RebuildClouds)
		log("RebuildClouds: ok=%s ret=%s", tostring(okR), tostring(eR))
	end
	Script.SetTimer(5000, function()
		local d2, h2 = gameTime()
		log("5s nach Set '%s': Tag %d, %.2f h, Regen %.3f", name, d2, h2, rain())
	end)
end

local function watchTick()
	local w = P.watch
	if not w then return end
	local d, h = gameTime()
	local r = rain()
	local okA, amt = pcall(System.GetCVar, "wh_env_RainCurrentAmount")
	local mark = ""
	if w.lastRain and math.abs(r - w.lastRain) > 0.05 then mark = "  <- Regen aendert sich" end
	if w.lastHour and h >= 0 and w.lastHour >= 0 and h < w.lastHour then mark = mark .. "  <- neuer Tag" end
	log("watch Tag %d %.2f h | Regen %.3f | RainCurrentAmount %s%s", d, h, r, okA and tostring(amt) or "?", mark)
	w.lastRain, w.lastHour = r, h
	w.timer = Script.SetTimer(w.sec * 1000, watchTick)
end

function P.Watch(sec)
	sec = tonumber(words(sec)[1]) or 10
	if P.watch then
		if P.watch.timer then Script.KillTimer(P.watch.timer) end
		P.watch = nil
	end
	if sec <= 0 then log("watch aus"); return end
	P.watch = { sec = sec }
	P.watch.timer = Script.SetTimer(0, watchTick)
	log("watch an, alle %.1fs", sec)
end

System.AddCCommand("mwp_dump", "MoodyWeatherProbe.Dump()", "MWProbe: EnvironmentModule/Calendar API + weather cvars")
System.AddCCommand("mwp_set", "MoodyWeatherProbe.SetLine('%line')", "MWProbe: <profile> [blend] [force] [rebuild]")
System.AddCCommand("mwp_watch", "MoodyWeatherProbe.Watch('%line')", "MWProbe: log game time + rain every [sec], 0 = off")
log("geladen: mwp_dump, mwp_set, mwp_watch")
