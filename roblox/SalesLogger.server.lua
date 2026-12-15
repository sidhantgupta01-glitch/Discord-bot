-- Posts Robux sales to a Discord channel.
-- Put this Script in ServerScriptService. Game Settings > Security > "Allow HTTP Requests" must be ON.
-- Paste your Discord webhook URL below, but swap "discord.com" for the relay host
-- (Discord blocks requests straight from Roblox). Never share or publish this URL.
local WEBHOOK = "https://webhook.lewisakura.moe/api/webhooks/PASTE_ID/PASTE_TOKEN"

local HttpService = game:GetService("HttpService")
local MarketplaceService = game:GetService("MarketplaceService")

local function post(player, itemName, price)
	task.spawn(function() -- never slow down or break the purchase itself
		local ok, err = pcall(function()
			HttpService:PostAsync(WEBHOOK, HttpService:JSONEncode({
				embeds = {{
					title = "💰 New purchase",
					description = player.Name .. " bought **" .. itemName .. "** for " .. tostring(price) .. " Robux",
					color = 15844367,
				}},
			}))
		end)
		if not ok then warn("Sale log failed:", err) end
	end)
end

local function info(id, infoType)
	local ok, data = pcall(MarketplaceService.GetProductInfo, MarketplaceService, id, infoType)
	if ok and data then return data.Name, data.PriceInRobux or "?" end
	return "item " .. id, "?"
end

-- Game passes: logged automatically
MarketplaceService.PromptGamePassPurchaseFinished:Connect(function(player, passId, wasPurchased)
	if wasPurchased then
		local name, price = info(passId, Enum.InfoType.GamePass)
		post(player, name, price)
	end
end)

-- Developer products: the game's existing ProcessReceipt must call this after it grants the item:
--   _G.LogSale(player, receiptInfo.ProductId)
_G.LogSale = function(player, productId)
	local name, price = info(productId, Enum.InfoType.Product)
	post(player, name, price)
end
