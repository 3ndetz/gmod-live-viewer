--[[
    agibox_stream — серверный Lua стримит СОСТОЯНИЕ мира по HTTP во внешний веб-viewer.
    srcds не рендерит пиксели (нет видеокарты/кадра), но состояние (кто где, куда смотрит,
    какие пропы и их габариты) он знает — вот его и шлём. На той стороне three.js лепит
    из этого сцену из коробок. Кривожопо, зато без гмод-клиента.

    Управление частотой/капом — конвары. Выключить: agibox_stream_rate 0.
]]

local RATE = CreateConVar("agibox_stream_rate", "0.3", FCVAR_ARCHIVE, "Секунд между кадрами (0=выкл)")
local MAX  = CreateConVar("agibox_stream_max",  "500", FCVAR_ARCHIVE, "Макс. энтить в кадре")
local URL  = "http://agibox_viewer:8300/ingest"

local WATCH = {          -- какие классы показываем (пропы/строения/оружие/NPC/транспорт)
    prop_physics = true, prop_ragdoll = true,
}
local function interesting(c)
    if WATCH[c] then return true end
    return c:StartWith("gmod_") or c:StartWith("sent_") or c:StartWith("m9k_")
        or c:StartWith("npc_") or c:StartWith("prop_") or c:StartWith("weapon_")
end

local function v3(v) return { math.Round(v.x), math.Round(v.y), math.Round(v.z) } end

-- НАСТОЯЩИЕ ХИТБОКСЫ вместо коробок по габаритам. Коробка по OBB врёт: у
-- дивана, лестницы или машины реальная форма другая. У физ-объекта есть его
-- собственная сетка (выпуклые куски) — её и шлём. Но только рядом с игроками и
-- с потолком: сетки тяжёлые, а смотреть всё равно интересно там, где движ.
local MESH_R    = CreateConVar("agibox_stream_mesh_radius", "700", FCVAR_ARCHIVE, "Радиус вокруг игроков, где шлём настоящие сетки")
local MESH_MAX  = CreateConVar("agibox_stream_mesh_max", "24", FCVAR_ARCHIVE, "Макс. сущностей с сеткой в кадре")
local MESH_TRIS = 300      -- потолок треугольников на сущность

local function physMesh(ent)
    local phys = ent:GetPhysicsObject()
    if not IsValid(phys) or not phys.GetMeshConvexes then return nil end
    local ok, convexes = pcall(function() return phys:GetMeshConvexes() end)
    if not ok or not convexes then return nil end
    local t, n = {}, 0
    for _, cx in ipairs(convexes) do
        for _, vert in ipairs(cx) do
            local p = vert.pos
            t[#t + 1] = math.Round(p.x); t[#t + 1] = math.Round(p.y); t[#t + 1] = math.Round(p.z)
            n = n + 1
            if n >= MESH_TRIS * 3 then return t end
        end
    end
    return (#t >= 9) and t or nil
end

local function nearPlayers(pos, r2)
    for _, p in ipairs(player.GetAll()) do
        if p:GetPos():DistToSqr(pos) < r2 then return true end
    end
    return false
end

-- ФИГУРА ИГРОКА вместо коробки. Полноценную модель во вьюер не утащить (это
-- MDL со скелетом и текстурами), но у игрока есть ХИТБОКСЫ — коробки на костях:
-- голова, грудь, руки, ноги. Из них собирается узнаваемый человечек, и он ещё
-- и честный: это ровно то, по чему регистрируются попадания.
local function hitboxes(ply)
    local set = ply:GetHitboxSet()
    if not set then return nil end
    local n = ply:GetHitBoxCount(set) or 0
    if n == 0 then return nil end
    local out = {}
    for i = 0, n - 1 do
        local bone = ply:GetHitBoxBone(i, set)
        local mn, mx = ply:GetHitBoxBounds(i, set)
        if bone and mn then
            local bpos, bang = ply:GetBonePosition(bone)
            if bpos then
                out[#out + 1] = {
                    p = v3(bpos),
                    a = { math.Round(bang.p), math.Round(bang.y), math.Round(bang.r) },
                    mn = v3(mn), mx = v3(mx),
                }
            end
        end
    end
    return (#out > 0) and out or nil
end

local function snapshot()
    local players = {}
    for _, p in ipairs(player.GetAll()) do
        local a = p:EyeAngles()
        local mn, mx = p:OBBMins(), p:OBBMaxs()
        players[#players + 1] = {
            n = p:Nick(), bot = p:IsBot(), hp = p:Health(), alive = p:Alive(),
            eye = v3(p:EyePos()), pos = v3(p:GetPos()),
            ang = { math.Round(a.p), math.Round(a.y), math.Round(a.r) },
            mn = v3(mn), mx = v3(mx),          -- настоящий габарит игрока, а не выдуманный
            hb = p:Alive() and hitboxes(p) or nil,   -- коробки костей -> фигура
        }
    end
    local es, cnt, cap = {}, 0, MAX:GetInt()
    local meshLeft, meshR2 = MESH_MAX:GetInt(), MESH_R:GetFloat() ^ 2
    for _, e in ipairs(ents.GetAll()) do
        if cnt >= cap then break end
        if IsValid(e) and not e:IsPlayer() and interesting(e:GetClass()) then
            local mn, mx = e:OBBMins(), e:OBBMaxs()
            local a = e:GetAngles()
            local rec = {
                c = e:GetClass(), m = e:GetModel() or "",
                pos = v3(e:GetPos()), ang = { math.Round(a.p), math.Round(a.y), math.Round(a.r) },
                mn = v3(mn), mx = v3(mx),
            }
            -- рядом с игроками отдаём настоящую форму, дальше хватит коробки
            if meshLeft > 0 and nearPlayers(e:GetPos(), meshR2) then
                local mesh = physMesh(e)
                if mesh then rec.mesh = mesh; meshLeft = meshLeft - 1 end
            end
            es[cnt + 1] = rec
            cnt = cnt + 1
        end
    end
    return util.TableToJSON({ t = math.Round(CurTime()), map = game.GetMap(),
        players = players, ents = es, count = cnt })
end

local function tick()
    if RATE:GetFloat() <= 0 then return end
    HTTP({
        url = URL, method = "POST", body = snapshot(), type = "application/json",
        success = function() end, failed = function() end,
    })
end

-- Разовый скан ГЕОМЕТРИИ КАРТЫ: стреляем сеткой лучей сверху вниз, берём высоту
-- поверхности мира (только браши, без пропов) -> проволочный рельеф во viewer.
-- Карта статична, поэтому считаем один раз и кешируем, потом периодически пере-шлём
-- (чтоб свежезагруженный viewer тоже получил).
local WORLD_URL = "http://agibox_viewer:8300/world"
local worldCache = nil
-- Берём НАВМЕШ карты, но не центры (это давало плоское облако — «один слой»),
-- а 4 УГЛА каждой площадки, разбитые на два треугольника. Так viewer лепит
-- настоящую 3D-поверхность пола: перепады высот, рампы, лестницы, разные уровни
-- — с окраской по высоте и тенями это уже объём, а не плоский снимок.
local function scanWorld()
    if worldCache then return worldCache end
    if not navmesh.IsLoaded() then return nil end
    local tris = {}      -- плоский массив вершин треугольников: x,y,z, x,y,z, ...
    local function push(v)
        tris[#tris + 1] = math.Round(v.x)
        tris[#tris + 1] = math.Round(v.y)
        tris[#tris + 1] = math.Round(v.z)
    end
    for _, area in ipairs(navmesh.GetAllNavAreas()) do
        if IsValid(area) then
            -- углы по кругу: 0=СЗ 1=СВ 2=ЮВ 3=ЮЗ -> квад = треуг(0,1,2)+(0,2,3)
            local c0, c1, c2, c3 = area:GetCorner(0), area:GetCorner(1), area:GetCorner(2), area:GetCorner(3)
            push(c0); push(c1); push(c2)
            push(c0); push(c2); push(c3)
        end
    end
    if #tris == 0 then return nil end
    worldCache = util.TableToJSON({ kind = "navmesh", tris = tris })
    return worldCache
end
local function sendWorld()
    local body = scanWorld()
    if not body then return end   -- навмеш ещё не готов — попробуем в следующий цикл
    HTTP({ url = WORLD_URL, method = "POST", body = body, type = "application/json",
        success = function() end, failed = function() end })
end
timer.Simple(12, sendWorld)
timer.Create("agibox_world", 60, 0, sendWorld)

timer.Create("agibox_stream", math.max(0.1, RATE:GetFloat()), 0, tick)
cvars.AddChangeCallback("agibox_stream_rate", function(_, _, new)
    local r = tonumber(new) or 0
    if timer.Exists("agibox_stream") then timer.Remove("agibox_stream") end
    if r > 0 then timer.Create("agibox_stream", math.max(0.1, r), 0, tick) end
end)

MsgN("[agibox_stream] стрим состояния -> " .. URL .. " каждые " .. RATE:GetFloat() .. "с")
