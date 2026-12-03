-- MoodyBench: fair A/B frame time logger (dev tool).
-- Alternates a cvar between two values (A B A B ... A), measures frame times per phase and
-- compares every B phase with the mean of its neighbouring A phases (cancels drift).
-- Commands (console):
--   mb_ab <cvar> <A> <B> [phaseSec=6] [pairs=6]  A/B run on any cvar, restores the value afterwards
--   mb_start [phaseSec] [pairs]   cloud prototype preset: r_VolumetricCloudsRaymarchStepNum
--                                 base (original) vs. base + 1 (adaptive), see mb_mode
--   mb_stop                       abort, restore the cvar
--   mb_mode <original|adaptive|debug>  cloud prototype switch: the prototype shader reads its
--                                 mode from r_VolumetricCloudsRaymarchStepNum % 4
--                                 (0 = original, 1 = adaptive, 3 = adaptive + debug tint)
--   mb_watch [sec]                raw logger: one line per interval (fps, frame times, scene), 0 = off
-- Stand still and do not look around during a run: phases with camera movement are invalid.
-- Everything goes to kcd.log with the tag [MoodyBench].

MoodyBench = MoodyBench or {}
local MB = MoodyBench
local CLOUD_CVAR = "r_VolumetricCloudsRaymarchStepNum"
local WARMUP = 1.5

-- Every line also lands in the in-game console, which cuts long lines off instead of wrapping (about 123
-- characters at 2560x1440, fewer at lower resolutions; measured 2026-12-03). So lines
-- longer than CONSOLE_COLS (tag included) are wrapped at a space; continuation lines are indented two more.
local CONSOLE_COLS = 80
local TAG = "[MoodyBench] "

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
	-- a format error must not break the run's timer chain (the cvar would stay at the B value)
	local ok, msg = pcall(string.format, fmt, ...)
	emit(ok and msg or tostring(fmt))
end

local function frameTime()
	local ok, dt = pcall(System.GetFrameTime)
	if ok and type(dt) == "number" and dt > 0 then return dt end
	local now = System.GetCurrTime()
	local d = MB._lastT and (now - MB._lastT) or 0
	MB._lastT = now
	return d
end

local function getCVar(name) return tostring(System.GetCVar(name)) end
local function setCVar(name, v) System.ExecuteCommand(name .. " " .. tostring(v)) end

local function cloudSteps() return tonumber(System.GetCVar(CLOUD_CVAR)) or 96 end
local function cloudBase(s) s = s or cloudSteps(); return s - (s % 4) end

local function camera()
	local okP, p = pcall(System.GetViewCameraPos)
	local okD, d = pcall(System.GetViewCameraDir)
	if not (okP and okD and p and d) then return nil end
	return { x = p.x, y = p.y, z = p.z, dx = d.x, dy = d.y, dz = d.z }
end

local function pitchDeg(c)
	if not c then return 0 end
	local z = math.max(-1, math.min(1, c.dz))
	return math.deg(math.asin(z))
end

local function angleDeg(a, b)
	if not (a and b) then return 0 end
	local d = a.dx * b.dx + a.dy * b.dy + a.dz * b.dz
	return math.deg(math.acos(math.max(-1, math.min(1, d))))
end

local function dist(a, b)
	if not (a and b) then return 0 end
	return math.sqrt((a.x - b.x) ^ 2 + (a.y - b.y) ^ 2 + (a.z - b.z) ^ 2)
end

local function scene()
	local rain, hour = -1, -1
	pcall(function() rain = EnvironmentModule.GetRainIntensity() end)
	pcall(function() hour = Calendar.GetWorldHourOfDay() end)
	return rain, hour
end

local function stats(t)
	local n = #t
	if n == 0 then return nil end
	local s = {}
	local sum = 0
	for i = 1, n do s[i] = t[i]; sum = sum + t[i] end
	table.sort(s)
	local mean = sum / n
	local var = 0
	for i = 1, n do var = var + (t[i] - mean) ^ 2 end
	local function pct(p) return s[math.max(1, math.min(n, math.floor(p * n + 0.5)))] end
	return { n = n, mean = mean * 1000, p50 = pct(0.5) * 1000, p95 = pct(0.95) * 1000, p99 = pct(0.99) * 1000,
		sd = math.sqrt(var / n) * 1000 }
end

local function median(t)
	if #t == 0 then return 0 end
	local s = {}
	for i = 1, #t do s[i] = t[i] end
	table.sort(s)
	local m = math.floor((#s + 1) / 2)
	if #s % 2 == 1 then return s[m] end
	return (s[m] + s[m + 1]) / 2
end

-- how much of the view is sky (from the pitch): only a rough proxy, logged per phase
local function skyShare(pitch)
	local sky = math.max(0, math.min(1, (pitch + 10) / 60))
	local label = (sky > 0.6) and "sky-heavy" or ((sky > 0.25) and "mixed" or "ground-heavy")
	return sky, label
end

---------------------------------------------------------------------------------------------
-- A/B benchmark

local function step(r)
	local dt = frameTime()
	local now = System.GetCurrTime()
	local ph = r.phases[r.i]
	if now - ph.t0 >= WARMUP and dt > 0 and dt < 1 then
		ph.samples[#ph.samples + 1] = dt
		local c = camera()
		ph.maxAngle = math.max(ph.maxAngle, angleDeg(ph.cam0, c))
		ph.maxMove = math.max(ph.maxMove, dist(ph.cam0, c))
	end
	if now - ph.t0 >= r.phaseSec + WARMUP then
		MB.finishPhase()
		r.i = r.i + 1
		if r.i > #r.phases then MB.finishRun(); return end
		MB.beginPhase()
	end
end

local function tick()
	local r = MB.run
	if not r then return end
	-- an error must not end the timer chain silently: the cvar would stay at the B value
	local ok, err = pcall(step, r)
	if not ok then
		MB.run = nil
		pcall(setCVar, r.cvar, r.restore)
		log("ERROR in run: %s - aborted, %s restored to %s", tostring(err), r.cvar, tostring(r.restore))
		return
	end
	if MB.run == r then r.timer = Script.SetTimer(0, tick) end
end

function MB.beginPhase()
	local r = MB.run
	local ph = r.phases[r.i]
	setCVar(r.cvar, ph.mode == "A" and r.a or r.b)
	ph.t0 = System.GetCurrTime()
	ph.cam0 = camera()
	ph.samples = {}
	ph.maxAngle, ph.maxMove = 0, 0
end

function MB.finishPhase()
	local r = MB.run
	local ph = r.phases[r.i]
	local st = stats(ph.samples)
	local rain, hour = scene()
	local pitch = pitchDeg(ph.cam0)
	local sky, label = skyShare(pitch)
	ph.valid = st ~= nil and ph.maxMove < 0.3 and ph.maxAngle < 3
	ph.st = st
	if not st then log("phase %d %s: no frames", r.i, ph.mode); return end
	log("phase %2d %s %s=%s frames=%d mean=%.3fms p50=%.3f p95=%.3f p99=%.3f sd=%.3f fps=%.1f | pitch=%.1f sky=%.2f (%s) rain=%.2f hour=%.2f moved=%.2fm turned=%.1fdeg %s",
		r.i, ph.mode, r.cvar, getCVar(r.cvar), st.n, st.mean, st.p50, st.p95, st.p99, st.sd,
		1000 / st.mean, pitch, sky, label, rain, hour, ph.maxMove, ph.maxAngle, ph.valid and "OK" or "INVALID (camera moved)")
end

function MB.finishRun()
	local r = MB.run
	MB.run = nil
	setCVar(r.cvar, r.restore)
	local diffs, pcts, aAll, bAll = {}, {}, {}, {}
	for i, ph in ipairs(r.phases) do
		if ph.valid then
			if ph.mode == "A" then aAll[#aAll + 1] = ph.st.mean else bAll[#bAll + 1] = ph.st.mean end
		end
		if ph.mode == "B" and ph.valid then
			local p, n = r.phases[i - 1], r.phases[i + 1]
			if p and n and p.valid and n.valid then
				local a = (p.st.mean + n.st.mean) / 2
				diffs[#diffs + 1] = ph.st.mean - a
				pcts[#pcts + 1] = (ph.st.mean - a) / a * 100
			end
		end
	end
	local ma, mb = median(aAll), median(bAll)
	log("RESULT %s pairs=%d  A=%s median=%.3fms (%.1f fps)  B=%s median=%.3fms (%.1f fps)  delta B-A (paired median)=%+.3fms (%+.1f%%)",
		r.cvar, #diffs, tostring(r.a), ma, ma > 0 and 1000 / ma or 0, tostring(r.b), mb, mb > 0 and 1000 / mb or 0,
		median(diffs), median(pcts))
	if #diffs == 0 then log("RESULT invalid: camera moved - stand still and do not look around") end
	log("RESULT negative = B faster. No difference can also mean a CPU limit.")
end

function MB.AB(cvar, a, b, phaseSec, pairs)
	if MB.run then log("already running - mb_stop to abort"); return end
	if not (cvar and a and b) then log("mb_ab <cvar> <A> <B> [phaseSec=6] [pairs=6]"); return end
	if System.GetCVar(cvar) == nil then log("unknown cvar %s", cvar); return end
	phaseSec = tonumber(phaseSec) or 6
	pairs = tonumber(pairs) or 6
	local r = { cvar = cvar, a = a, b = b, phaseSec = phaseSec, restore = getCVar(cvar), phases = {}, i = 1 }
	for k = 1, pairs do
		r.phases[#r.phases + 1] = { mode = "A" }
		r.phases[#r.phases + 1] = { mode = "B" }
	end
	r.phases[#r.phases + 1] = { mode = "A" }
	MB.run = r
	local rain, hour = scene()
	log("START %s A=%s B=%s: %d phases of %.1fs (+%.1fs warm-up), restore %s, rain=%.2f hour=%.2f - stand still!",
		cvar, tostring(a), tostring(b), #r.phases, phaseSec, WARMUP, r.restore, rain, hour)
	MB._lastT = nil
	MB.beginPhase()
	r.timer = Script.SetTimer(0, tick)
end

-- cloud prototype preset: original (base) vs. adaptive (base + 1)
function MB.Start(phaseSec, pairs)
	local base = cloudBase()
	MB.AB(CLOUD_CVAR, base, base + 1, phaseSec, pairs)
end

function MB.Stop()
	if MB.run then
		if MB.run.timer then Script.KillTimer(MB.run.timer) end
		setCVar(MB.run.cvar, MB.run.restore)
		MB.run = nil
		log("aborted")
	end
end

function MB.Mode(m)
	local b = cloudBase()
	local add = ({ original = 0, adaptive = 1, debug = 3 })[tostring(m or "")]
	if not add then log("mb_mode original|adaptive|debug (current %s=%d)", CLOUD_CVAR, cloudSteps()); return end
	setCVar(CLOUD_CVAR, b + add)
	log("mode %s -> %s=%d", m, CLOUD_CVAR, b + add)
end

---------------------------------------------------------------------------------------------
-- raw watcher

local function watchTick()
	local w = MB.watch
	if not w then return end
	local dt = frameTime()
	if dt > 0 and dt < 1 then w.samples[#w.samples + 1] = dt end
	local now = System.GetCurrTime()
	if now - w.t0 >= w.sec then
		local st = stats(w.samples)
		local c = camera()
		local rain, hour = scene()
		if st then
			log("WATCH frames=%d mean=%.3fms p95=%.3f p99=%.3f fps=%.1f | pitch=%.1f rain=%.2f hour=%.2f pos=%.1f,%.1f,%.1f",
				st.n, st.mean, st.p95, st.p99, 1000 / st.mean, pitchDeg(c), rain, hour,
				c and c.x or 0, c and c.y or 0, c and c.z or 0)
		end
		w.t0, w.samples = now, {}
	end
	w.timer = Script.SetTimer(0, watchTick)
end

function MB.Watch(sec)
	sec = tonumber(sec) or 2
	if MB.watch then
		if MB.watch.timer then Script.KillTimer(MB.watch.timer) end
		MB.watch = nil
	end
	if sec <= 0 then log("watch off"); return end
	MB.watch = { sec = sec, t0 = System.GetCurrTime(), samples = {} }
	MB.watch.timer = Script.SetTimer(0, watchTick)
	log("watch on, every %.1fs", sec)
end

-- %1/%2 placeholders make the console refuse the command unless every argument is given, so the
-- commands take '%line' (arrives wrapped in double quotes) and split it here
local function args(line)
	local out = {}
	for w in tostring(line or ""):gsub('"', ""):gmatch("[^%s]+") do
		if not w:match("^%%") then out[#out + 1] = w end
	end
	return out
end
function MB.ABLine(line) local a = args(line); MB.AB(a[1], a[2], a[3], a[4], a[5]) end
function MB.StartLine(line) local a = args(line); MB.Start(a[1], a[2]) end
function MB.ModeLine(line) MB.Mode(args(line)[1]) end
function MB.WatchLine(line) MB.Watch(args(line)[1]) end

System.AddCCommand("mb_ab", "MoodyBench.ABLine('%line')", "MoodyBench: <cvar> <A> <B> [phaseSec=6] [pairs=6] A/B frame time run")
System.AddCCommand("mb_start", "MoodyBench.StartLine('%line')", "MoodyBench: cloud prototype A/B original vs. adaptive [phaseSec] [pairs]")
System.AddCCommand("mb_stop", "MoodyBench.Stop()", "MoodyBench: abort and restore the cvar")
System.AddCCommand("mb_mode", "MoodyBench.ModeLine('%line')", "MoodyBench: cloud prototype original|adaptive|debug")
System.AddCCommand("mb_watch", "MoodyBench.WatchLine('%line')", "MoodyBench: raw logger every [sec], 0 = off")
log("loaded: mb_ab, mb_start, mb_stop, mb_mode, mb_watch")
