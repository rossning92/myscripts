local awful = require("awful")
local status_widget = require("status-widget")

local gpu_widget = {}

local function worker()
    if os.execute("command -v nvidia-smi >/dev/null 2>&1") ~= true then
        return nil
    end

    local widget = status_widget.new("\u{f08ae}")

    -- `-l 1` reports GPU data every 1 second
    awful.spawn.with_line_callback('nvidia-smi --query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total --format=csv,noheader,nounits -l 1', {
        stdout = function(line)
            local utilization, temperature, memory_used, memory_total =
                line:match("(%d+)%s*,%s*(%d+)%s*,%s*(%d+)%s*,%s*(%d+)")
            local values = {}
            if utilization then
                values[#values + 1] = utilization .. "%"
                values[#values + 1] = temperature .. "°C"
            end
            memory_used = tonumber(memory_used)
            memory_total = tonumber(memory_total)
            if memory_used and memory_total and memory_total > 0 then
                values[#values + 1] = string.format("%.1fG (%d%%)", memory_used / 1024,
                    math.floor(memory_used / memory_total * 100 + 0.5))
            end
            widget:set_reading(table.concat(values, " "))
        end
    })

    return widget
end

return setmetatable(gpu_widget, {
    __call = function(_)
        return worker()
    end
})
