local awful = require("awful")
local status_widget = require("status-widget")

local disk_usage_widget = {}

local function worker()
    local widget = status_widget.new("\u{f0a0}")
    local _, timer = awful.widget.watch(
        "df --output=pcent /",
        5,
        function(widget, stdout)
            local percentage = stdout:match("\n%s*(%d+)%%")
            if percentage then
                widget:set_reading(string.format("%-3s", math.min(tonumber(percentage), 99) .. "%"))
            end
        end,
        widget
    )

    widget.disk_timer = timer
    return widget
end

return setmetatable(disk_usage_widget, {
    __call = function(_)
        return worker()
    end
})
