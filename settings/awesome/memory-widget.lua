local awful = require("awful")
local status_widget = require("status-widget")

local memory_widget = {}

local function worker()
    local widget = status_widget.new("\u{efc5}")
    local _, timer = awful.widget.watch(
        "free -b",
        1,
        function(widget, stdout)
            local total, used = stdout:match("Mem:%s+(%S+)%s+(%S+)")
            if total and used then
                local percentage = math.floor(tonumber(used) / tonumber(total) * 100 + 0.5)
                widget:set_reading(string.format("%-3s", math.min(percentage, 99) .. "%"))
            end
        end,
        widget
    )

    widget.memory_timer = timer
    return widget
end

return setmetatable(memory_widget, {
    __call = function(_)
        return worker()
    end
})
