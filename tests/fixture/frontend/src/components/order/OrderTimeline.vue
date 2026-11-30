<template>
  <ul class="timeline">
    <li v-for="s in steps" :key="s.id">{{ s.label }}</li>
  </ul>
</template>

<script setup>
import { ref } from 'vue'

const props = defineProps({ orderId: Number })
const steps = ref([])
</script>
