local beautiful = require("beautiful")
local wibox = require("wibox")
local dpi = require("beautiful.xresources").apply_dpi

local status_widget = {}

function status_widget.new(glyph)
    local text = wibox.widget.textbox()
    text:set_font(beautiful.status_font)
    text:set_text(glyph)

    local underline = beautiful.status_underline or dpi(3)
    local widget = wibox.container.margin(text, 0, 0, 0, underline, beautiful.border_focus)

    function widget:set_reading(value, icon)
        text:set_text((icon or glyph) .. " " .. value)
    end

    return widget
end

return status_widget
