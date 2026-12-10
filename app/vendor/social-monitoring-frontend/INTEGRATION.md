# Frontend wiring for Element

These are the only edits needed in files that already exist in your project.

## 1. `src/router/AppRouter.tsx`

Imports (next to the Baidu imports):

```tsx
/* Element */
import ElementOverviewPage from "../pages/element/ElementOverviewPage";
import ElementPipelinesPage from "../pages/element/ElementPipelinesPage";
import ElementRoomsPage from "../pages/element/ElementRoomsPage";
import ElementLogsPage from "../pages/element/ElementLogsPage";
import ElementStatisticsPage from "../pages/element/ElementStatisticsPage";
```

Routes (next to the Baidu routes):

```tsx
{/* Element */}
<Route path="/element">
    <Route index element={<ElementOverviewPage />} />
    <Route path="pipelines" element={<ElementPipelinesPage />} />
    <Route path="rooms" element={<ElementRoomsPage />} />
    <Route path="logs" element={<ElementLogsPage />} />
    <Route path="statistics" element={<ElementStatisticsPage />} />
</Route>
```

## 2. `src/config/navigation.tsx`

Add this entry to the sidebar list (add the icon import from step 4; the other icons are already imported there):

```tsx
{
    label: "Element",
    icon: HubRoundedIcon,
    children: [
        { label: "Overview", icon: DashboardRoundedIcon, path: "/element", indent: true },
        { label: "Pipelines", icon: StorageRoundedIcon, path: "/element/pipelines", indent: true },
        { label: "Rooms", icon: KeyRoundedIcon, path: "/element/rooms", indent: true },
        { label: "Logs", icon: ArticleRoundedIcon, path: "/element/logs", indent: true },
        { label: "Statistics", icon: BarChartRoundedIcon, path: "/element/statistics", indent: true },
    ],
},
```

## 3. `src/utils/platformMeta.tsx` (optional)

Only needed if you want this platform's name/icon wherever the dashboard lists platforms
(Baidu Tieba is not registered there either). Add the import and the entry:

```tsx
import HubRoundedIcon from "@mui/icons-material/HubRounded";

"element": {
    label: "Element",
    icon: <HubRoundedIcon fontSize="small" />,
},
```

## 4. `src/config/navigation.tsx` imports

Add this import (the other icons used above are already imported there):

```tsx
import HubRoundedIcon from "@mui/icons-material/HubRounded";
```

## 5. `src/components/dashboard/TranslationStatsCard.tsx` (optional)

Only if the translation job also processes this platform:

```tsx
{ value: "element", label: "Element" },
```
