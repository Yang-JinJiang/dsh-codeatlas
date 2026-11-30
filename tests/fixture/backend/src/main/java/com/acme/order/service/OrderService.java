package com.acme.order.service;

import com.acme.order.mapper.OrderMapper;
import com.acme.order.mapper.StockMapper;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

@Service
public class OrderService {

    @Autowired
    private OrderMapper orderMapper;

    @Autowired
    private StockMapper stockMapper;

    public Object createOrder(Object dto) {
        Object order = buildOrder(dto);
        orderMapper.insert(order);
        stockMapper.deduct(order);
        return order;
    }

    public Object findDetail(Long id) {
        Object order = orderMapper.selectById(id);
        return order;
    }

    public void cancel(Long id) {
        orderMapper.updateStatus(id, "CANCELLED");
    }

    private Object buildOrder(Object dto) {
        return dto;
    }
}
